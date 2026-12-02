"""The LLM pass.

A model reading a whole contest repo produces plausible nonsense. A model
reading a *specific invariant* and asked one narrow question about it produces
something an auditor can check in thirty seconds. This module does the second.

The constraints are the point:

* the model only ever sees an invariant that the extractor already found, with
  its file, line and expression
* every claim must cite that invariant's location, or the claim is discarded
* the reasoning is stored on the candidate, so a judge can audit it
* ``--dry-run`` shows exactly what would be sent, with no model call

The model is reached through the Gumloop inference client, which is optional.
If it is not configured, the pass degrades to a deterministic heuristic that
asks the same questions and answers them from the code shape alone. That keeps
the tool usable offline and keeps the tests hermetic.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

from .invariants import Invariant, InvariantKind
from .parser import FunctionInfo
from .project import Project
from .triage import Candidate, Severity, Status

# --- Prompts -------------------------------------------------------------

SYSTEM_PROMPT = """\
You are a smart contract auditor triaging a competitive audit. You are given
exactly one constraint that the code declares, and the function it lives in.

Your job is to say whether that constraint looks violatable, and why. You are
not asked to find bugs in general, and you must not comment on anything outside
the constraint you were given.

Rules:
- Answer with JSON only. No prose before or after.
- Every claim must reference the constraint's location, given to you as
  `location`. If you cannot tie a claim to that location, omit the claim.
- If the constraint looks sound, say so. A confident "this holds" is a useful
  answer and saves the auditor an hour.
- Do not invent function names, variables, or files that are not in the input.
"""


def build_prompt(inv: Invariant, fn: FunctionInfo | None, source_excerpt: str = "") -> str:
    """The exact user message for one invariant."""
    lines = [
        f"Constraint location: {inv.location}",
        f"Constraint kind: {inv.kind.value}",
        f"Constraint expression: {inv.expression}",
    ]
    if inv.message:
        lines.append(f"Revert message: {inv.message}")
    if inv.contract:
        lines.append(f"Contract: {inv.contract}")
    if fn is not None:
        lines.append(f"Function: {fn.qualified} ({fn.visibility or 'internal'})")
        if fn.modifiers:
            lines.append(f"Modifiers: {', '.join(fn.modifiers)}")
    if source_excerpt:
        lines.append("")
        lines.append("Surrounding source:")
        lines.append("```")
        lines.append(source_excerpt.strip())
        lines.append("```")
    lines.append("")
    lines.append(
        "Answer with JSON: "
        '{"violatable": true|false, "confidence": 0.0-1.0, '
        '"severity": "critical|high|medium|low|info", '
        '"reasoning": "one or two sentences", '
        '"citations": ["<location>"]}'
    )
    return "\n".join(lines)


# --- Response parsing ----------------------------------------------------


@dataclass
class ModelClaim:
    """One model verdict on one invariant."""

    invariant: Invariant
    violatable: bool
    confidence: float
    severity: Severity
    reasoning: str
    citations: tuple[str, ...] = ()
    accepted: bool = True
    rejection: str = ""
    backend: str = "heuristic"

    def to_dict(self) -> dict[str, object]:
        return {
            "location": self.invariant.location,
            "expression": self.invariant.expression,
            "violatable": self.violatable,
            "confidence": self.confidence,
            "severity": self.severity.value,
            "reasoning": self.reasoning,
            "citations": list(self.citations),
            "accepted": self.accepted,
            "rejection": self.rejection,
            "backend": self.backend,
        }


_SEVERITIES = {s.value: s for s in Severity}


def parse_response(text: str, inv: Invariant) -> ModelClaim:
    """Parse a model reply, enforcing the citation rule.

    A claim that does not cite the invariant's own location is discarded. That
    is the whole safety property: the model cannot smuggle in a finding about
    code the extractor never looked at.
    """
    payload = _extract_json(text)
    if payload is None:
        return ModelClaim(
            invariant=inv,
            violatable=False,
            confidence=0.0,
            severity=Severity.INFO,
            reasoning="model reply was not valid JSON; discarded",
            accepted=False,
            rejection="unparseable response",
        )

    citations = tuple(str(c) for c in payload.get("citations") or ())
    reasoning = str(payload.get("reasoning") or "").strip()
    severity = _SEVERITIES.get(str(payload.get("severity", "info")).lower(), Severity.INFO)
    try:
        confidence = max(0.0, min(1.0, float(payload.get("confidence", 0.0))))
    except (TypeError, ValueError):
        confidence = 0.0
    violatable = bool(payload.get("violatable", False))

    claim = ModelClaim(
        invariant=inv,
        violatable=violatable,
        confidence=confidence,
        severity=severity,
        reasoning=reasoning,
        citations=citations,
    )

    # The citation rule. A claim must point at the invariant it was asked about.
    if violatable and inv.location not in citations:
        claim.accepted = False
        claim.rejection = f"no citation of {inv.location}"
        claim.violatable = False
        claim.confidence = 0.0
        claim.severity = Severity.INFO
    elif not reasoning:
        claim.accepted = False
        claim.rejection = "empty reasoning"

    return claim


def _extract_json(text: str) -> dict | None:
    """Pull the first JSON object out of a model reply."""
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text).strip()
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass
    # Fall back to the outermost braces.
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        parsed = json.loads(text[start : end + 1])
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


# --- Heuristic backend ---------------------------------------------------
#
# Used when no model is configured, and in tests. It asks the same question and
# answers it from the shape of the constraint. It is deliberately conservative:
# it only raises confidence for the patterns that actually correlate with bugs.

_SUSPICIOUS = (
    # A guard that compares against a cached value rather than a live one.
    (re.compile(r"\b(cached|stored|last|previous|old)\w*\b", re.IGNORECASE), 0.3, "compares against a cached value"),
    # An equality check on a balance or supply, which breaks on rounding.
    (re.compile(r"(==)\s*\w*(balance|supply|total)", re.IGNORECASE), 0.3, "exact equality on a value that can drift"),
    # A timestamp or block number comparison, which is manipulable.
    (re.compile(r"\b(block\.timestamp|block\.number|now)\b", re.IGNORECASE), 0.3, "depends on block timing"),
    # A bound with no lower bound.
    (re.compile(r"^\s*\w+\s*<=\s*", re.IGNORECASE), 0.15, "upper bound with no lower bound"),
    # A guard on a value the caller supplies.
    (re.compile(r"\b(amount|value|shares|assets)\b.*(<=|>=|<|>)", re.IGNORECASE), 0.15, "bounds a caller-supplied value"),
)


def heuristic_claim(inv: Invariant, fn: FunctionInfo | None = None) -> ModelClaim:
    """A deterministic verdict, used when no model is available."""
    score = 0.0
    reasons: list[str] = []

    for pattern, weight, reason in _SUSPICIOUS:
        if pattern.search(inv.expression):
            score += weight
            reasons.append(reason)

    # Access checks on a function that also takes a caller-supplied value are
    # the classic confused-deputy shape.
    if inv.kind is InvariantKind.ACCESS and fn is not None and fn.params:
        score += 0.1
        reasons.append("access check on a function with parameters")

    # A bare require with no comparison tells us almost nothing.
    if inv.kind is InvariantKind.REQUIRE and not re.search(r"[<>=!]", inv.expression):
        score = max(0.0, score - 0.1)
        reasons.append("guard has no comparison to reason about")

    confidence = round(min(0.6, max(0.05, score)), 2)
    violatable = confidence >= 0.25

    if reasons:
        reasoning = "; ".join(reasons)
    else:
        reasoning = "no pattern in this constraint suggests it is violatable"

    severity = Severity.INFO
    if violatable:
        severity = Severity.MEDIUM if inv.kind in (InvariantKind.ACCESS, InvariantKind.BOUND) else Severity.LOW

    return ModelClaim(
        invariant=inv,
        violatable=violatable,
        confidence=confidence,
        severity=severity,
        reasoning=reasoning,
        citations=(inv.location,) if violatable else (),
        backend="heuristic",
    )


# --- Model backend -------------------------------------------------------


def _client():
    """The Gumloop inference client, or None when unavailable."""
    try:
        from gumloop import Gumloop

        return Gumloop()
    except Exception:  # noqa: BLE001 - no SDK or no credentials means no model
        return None


def model_claim(inv: Invariant, fn: FunctionInfo | None, excerpt: str = "", model: str = "") -> ModelClaim:
    """Ask a model about one invariant, falling back to the heuristic."""
    client = _client()
    if client is None:
        return heuristic_claim(inv, fn)

    model = model or os.environ.get("CONTEST_TRIAGE_MODEL", "claude-haiku-5-5")
    prompt = build_prompt(inv, fn, excerpt)
    try:
        response = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=0,
        )
        text = response.choices[0].message.content or ""
    except Exception as exc:  # noqa: BLE001 - any model failure degrades to the heuristic
        claim = heuristic_claim(inv, fn)
        claim.reasoning = f"model call failed ({exc}); heuristic used: {claim.reasoning}"
        return claim

    claim = parse_response(text, inv)
    claim.backend = f"model:{model}"
    return claim


# --- The pass ------------------------------------------------------------


@dataclass
class LLMPassResult:
    """What the pass produced, and what it refused."""

    claims: list[ModelClaim] = field(default_factory=list)
    dry_run: bool = False
    prompts: list[tuple[str, str]] = field(default_factory=list)

    @property
    def accepted(self) -> list[ModelClaim]:
        return [c for c in self.claims if c.accepted]

    @property
    def rejected(self) -> list[ModelClaim]:
        return [c for c in self.claims if not c.accepted]

    def to_dict(self) -> dict[str, object]:
        return {
            "dry_run": self.dry_run,
            "claims": [c.to_dict() for c in self.claims],
            "accepted": len(self.accepted),
            "rejected": len(self.rejected),
        }


def _excerpt_for(project: Project, inv: Invariant, radius: int = 6) -> str:
    """A few lines around the invariant, for the model's context."""
    for f in project.files:
        if f.file != inv.file:
            continue
        path = project.root / inv.file
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return ""
        start = max(0, inv.line - radius - 1)
        end = min(len(lines), inv.line + radius)
        return "\n".join(lines[start:end])
    return ""


def run_pass(
    project: Project,
    invariants: list[Invariant] | None = None,
    dry_run: bool = False,
    model: str = "",
    limit: int | None = None,
) -> LLMPassResult:
    """Run the constrained model pass over a project's invariants.

    ``dry_run`` builds every prompt and calls nothing, so you can read exactly
    what the model would be asked before spending a token.
    """
    result = LLMPassResult(dry_run=dry_run)
    targets = invariants if invariants is not None else project.invariants
    if limit is not None:
        targets = targets[:limit]

    fns = {(f.contract, f.name): f for f in project.functions}

    for inv in targets:
        fn = fns.get((inv.contract, inv.function))
        excerpt = _excerpt_for(project, inv)

        if dry_run:
            result.prompts.append((SYSTEM_PROMPT, build_prompt(inv, fn, excerpt)))
            continue

        result.claims.append(model_claim(inv, fn, excerpt, model))

    return result


def claims_to_candidates(result: LLMPassResult) -> list[Candidate]:
    """Turn accepted, violatable claims into candidates.

    Only claims that survived the citation rule become candidates, and they
    arrive at the severity the model proposed with the model's confidence. A
    claim that says the constraint holds produces nothing — that is a real
    answer, not a failure.
    """
    out: list[Candidate] = []
    for claim in result.accepted:
        if not claim.violatable:
            continue
        out.append(
            Candidate(
                title=f"Possible violation of {claim.invariant.kind.value} at {claim.invariant.location}",
                invariant=claim.invariant,
                severity=claim.severity,
                status=Status.NEW,
                confidence=claim.confidence,
                notes=f"[{claim.backend}] {claim.reasoning}",
            )
        )
    return out
