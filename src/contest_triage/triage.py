"""Candidate findings and their triage.

A candidate is a suspicion: "this invariant can be violated". Triage ranks
candidates by how much work has already been done on them and how plausible
they are, so you spend your contest hours on the ones that will actually pay.

The ranking is deliberately explainable. Every score is a sum of named
contributions, and the report prints them, so you can argue with the tool
instead of guessing why it ranked something low.

v0.1.0 adds three signals that the v0.0.1 weights could not express:

* **documented** — the invariant came from a comment or NatSpec, so the
  protocol itself claimed it holds. Breaking a documented invariant is the
  cleanest finding shape there is.
* **regression** — the guard existed in a base version and does not now. A diff
  is the strongest evidence a judge can be handed.
* **unguarded** — the function is externally callable with no guard at all.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from .invariants import Invariant, InvariantKind


class Severity(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"

    @property
    def weight(self) -> float:
        return {
            Severity.CRITICAL: 1.0,
            Severity.HIGH: 0.75,
            Severity.MEDIUM: 0.5,
            Severity.LOW: 0.25,
            Severity.INFO: 0.1,
        }[self]


class Status(str, Enum):
    """Where a candidate stands in the triage funnel."""

    NEW = "new"
    INVESTIGATING = "investigating"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    KNOWN = "known"  # already reported by someone else / documented


@dataclass
class Candidate:
    """A suspected invariant violation."""

    title: str
    invariant: Invariant | None = None
    severity: Severity = Severity.MEDIUM
    status: Status = Status.NEW
    # How hard it is to exploit: 0 = trivial, 1 = very hard.
    difficulty: float = 0.5
    # How confident you are the bug is real: 0..1.
    confidence: float = 0.5
    # Does it need a privileged caller?
    privileged: bool = False
    # Does it need an unlikely external condition?
    conditional: bool = False
    # Is this a guard that existed in a base version and no longer does?
    regression: bool = False
    # Is the function externally callable with no guard at all?
    unguarded: bool = False
    notes: str = ""
    poc: str = ""

    @property
    def documented(self) -> bool:
        """The invariant came from a comment or NatSpec, not a guard."""
        return self.invariant is not None and self.invariant.source == "comment"

    def score(self) -> tuple[float, list[tuple[str, float]]]:
        """Return the total score and the named contributions that made it."""
        parts: list[tuple[str, float]] = []

        base = self.severity.weight * 40.0
        parts.append((f"severity={self.severity.value}", base))

        conf = self.confidence * 25.0
        parts.append((f"confidence={self.confidence:.2f}", conf))

        # Easy bugs are worth more per hour of work.
        ease = (1.0 - self.difficulty) * 15.0
        parts.append((f"ease={1.0 - self.difficulty:.2f}", ease))

        # Privileged and conditional findings are usually judged lower.
        if self.privileged:
            parts.append(("privileged caller", -10.0))
        if self.conditional:
            parts.append(("unlikely precondition", -8.0))

        # A PoC is the single strongest signal in a competitive audit.
        if self.poc:
            parts.append(("has PoC", 12.0))

        # A regression has a diff attached, which judges reward.
        if self.regression:
            parts.append(("regression vs base", 14.0))

        # A documented invariant is the protocol's own claim, so breaking it is
        # unambiguous. This is the cleanest finding shape available.
        if self.documented:
            parts.append(("documented invariant", 8.0))

        # An unguarded external function is a lead, not a finding, so it is a
        # small nudge rather than a bonus.
        if self.unguarded:
            parts.append(("no guard at all", 4.0))

        # Invariant kind nudges: access-control and bound violations pay best.
        if self.invariant is not None:
            bump = {
                InvariantKind.ACCESS: 6.0,
                InvariantKind.BOUND: 5.0,
                InvariantKind.ASSERT: 4.0,
                InvariantKind.REQUIRE: 2.0,
                InvariantKind.CONSTRAINT: 3.0,
                InvariantKind.REVERT: 0.0,
            }.get(self.invariant.kind, 0.0)
            if bump:
                parts.append((f"kind={self.invariant.kind.value}", bump))

        # Status adjustments: a known issue is worth nothing.
        if self.status is Status.KNOWN:
            parts.append(("already known", -100.0))
        elif self.status is Status.REJECTED:
            parts.append(("rejected", -100.0))
        elif self.status is Status.CONFIRMED:
            parts.append(("confirmed", 10.0))

        total = sum(v for _, v in parts)
        return round(total, 2), parts

    def to_dict(self) -> dict[str, object]:
        total, parts = self.score()
        return {
            "title": self.title,
            "severity": self.severity.value,
            "status": self.status.value,
            "difficulty": self.difficulty,
            "confidence": self.confidence,
            "privileged": self.privileged,
            "conditional": self.conditional,
            "regression": self.regression,
            "unguarded": self.unguarded,
            "documented": self.documented,
            "score": total,
            "score_breakdown": [{"reason": r, "points": round(p, 2)} for r, p in parts],
            "invariant": self.invariant.to_dict() if self.invariant else None,
            "notes": self.notes,
            "has_poc": bool(self.poc),
        }


@dataclass
class TriageReport:
    """Ranked candidates plus the funnel summary."""

    scope_name: str
    candidates: list[Candidate] = field(default_factory=list)
    invariants: list[Invariant] = field(default_factory=list)
    # Which parser ran, so the report never overstates its own confidence.
    backends: dict[str, str] = field(default_factory=dict)
    # Suppressions applied, for the "Dropped" section.
    suppressions: list[dict[str, object]] = field(default_factory=list)

    def ranked(self) -> list[Candidate]:
        """Candidates sorted by score, highest first."""
        return sorted(self.candidates, key=lambda c: c.score()[0], reverse=True)

    def actionable(self) -> list[Candidate]:
        """Ranked candidates that are still worth working on."""
        return [
            c for c in self.ranked()
            if c.status in (Status.NEW, Status.INVESTIGATING, Status.CONFIRMED)
        ]

    def status_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for c in self.candidates:
            counts[c.status.value] = counts.get(c.status.value, 0) + 1
        return dict(sorted(counts.items(), key=lambda kv: -kv[1]))

    def to_dict(self) -> dict[str, object]:
        return {
            "scope": self.scope_name,
            "summary": {
                "invariants": len(self.invariants),
                "candidates": len(self.candidates),
                "actionable": len(self.actionable()),
                "status_counts": self.status_counts(),
                "backends": self.backends,
            },
            "candidates": [c.to_dict() for c in self.ranked()],
            "invariants": [i.to_dict() for i in self.invariants],
            "suppressions": self.suppressions,
        }

    def to_markdown(self) -> str:
        return render_markdown(self)


def render_markdown(report: TriageReport) -> str:
    lines: list[str] = []
    lines.append(f"# Triage report: {report.scope_name}")
    lines.append("")

    actionable = report.actionable()
    lines.append(
        f"**{len(report.invariants)} invariants extracted**, "
        f"{len(report.candidates)} candidates, {len(actionable)} actionable."
    )
    if report.status_counts():
        parts = ", ".join(f"{k} ×{v}" for k, v in report.status_counts().items())
        lines.append(f"Status: {parts}")
    if report.backends:
        parts = ", ".join(f"{k}: {v}" for k, v in report.backends.items())
        lines.append(f"Parser: {parts}")
    lines.append("")

    if actionable:
        lines.append("## Ranked candidates")
        lines.append("")
        lines.append("| # | Score | Sev | Title | Location | Why |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for n, c in enumerate(actionable, 1):
            total, parts = c.score()
            why = ", ".join(f"{r} {p:+.0f}" for r, p in parts if abs(p) >= 5)
            loc = c.invariant.location if c.invariant else "—"
            title = c.title.replace("|", "\\|")[:70]
            lines.append(
                f"| {n} | {total:.1f} | {c.severity.value} | {title} | `{loc}` | {why} |"
            )
        lines.append("")

    dropped = [c for c in report.ranked() if c.status in (Status.KNOWN, Status.REJECTED)]
    if dropped:
        lines.append("## Dropped")
        lines.append("")
        for c in dropped:
            reason = "already known" if c.status is Status.KNOWN else "rejected"
            lines.append(f"- **{c.title}** — {reason}" + (f" ({c.notes})" if c.notes else ""))
        lines.append("")

    if report.invariants:
        lines.append("## Extracted invariants")
        lines.append("")
        lines.append("| Kind | Location | Function | Expression | Source |")
        lines.append("| --- | --- | --- | --- | --- |")
        for i in report.invariants:
            expr = i.expression.replace("|", "\\|")[:80]
            fn = i.qualified_function or "—"
            lines.append(
                f"| `{i.kind.value}` | `{i.location}` | {fn} | `{expr}` | {i.source} |"
            )
        lines.append("")

    return "\n".join(lines)
