"""Known-issue ingestion.

Every contest ships a README with a "known issues" section, and by the time you
read it there are already submissions. Both are suppression lists: a finding
that overlaps either one is worth zero, and writing it up is the single most
common way to waste a contest hour.

This module turns those into machine-readable suppressions:

* parse a README's known-issues section into entries
* parse a list of existing submissions (from a JSON export or a contest API)
* match a candidate against both, by location and by keyword overlap
* mark the match as ``known`` so it drops out of the ranking

Matching is deliberately conservative, and getting that balance right is the
whole difficulty. A false suppression costs you a real finding, which is far
worse than a false negative, so a candidate is only suppressed when:

* its location matches a known issue's location exactly, or
* it shares at least two *distinctive* content words with the issue, where
  distinctive means the word is not audit boilerplate and not a path fragment

The first version of this matched on any two shared words, which suppressed
five of six candidates in a test fixture because they all shared "src", "vault"
and "sol". That is the failure mode this module exists to avoid, so the
vocabulary filter below is load-bearing, not decoration.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .triage import Candidate, Status

# --- Known issues from a README -----------------------------------------

_KNOWN_HEADINGS = re.compile(
    r"^#{1,6}\s*(known\s+issues?|out\s+of\s+scope|previously\s+reported"
    r"|already\s+known|do\s+not\s+report|excluded)\b.*$",
    re.IGNORECASE | re.MULTILINE,
)
_ANY_HEADING = re.compile(r"^#{1,6}\s+.*$", re.MULTILINE)
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+(?P<text>.+)$")


@dataclass(frozen=True)
class KnownIssue:
    """One entry from a known-issues list."""

    text: str
    source: str = ""
    location: str = ""
    keywords: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "text": self.text,
            "source": self.source,
            "location": self.location,
            "keywords": list(self.keywords),
        }


# Words that carry no discriminating power in an audit context. Anything here
# is dropped before matching, because two findings sharing only these are not
# the same finding.
_BOILERPLATE = {
    # English function words and connectives.
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being", "to",
    "of", "in", "on", "at", "for", "with", "and", "or", "but", "not", "no",
    "can", "could", "would", "should", "may", "might", "will", "shall", "this",
    "that", "these", "those", "it", "its", "as", "by", "from", "when", "if",
    "then", "than", "which", "there", "here", "also", "only", "any", "all",
    "some", "such", "into", "does", "do", "did", "has", "have", "had", "we",
    "you", "they", "i", "us", "our", "their", "them", "he", "she", "his",
    "her", "who", "what", "how", "why", "where", "while", "because", "so",
    "very", "just", "more", "most", "less", "least", "other", "another",
    "each", "every", "both", "either", "neither", "same", "different", "via",
    "per", "upon", "under", "over", "after", "before", "during", "against",
    # Audit meta-vocabulary: every finding uses these, so they never
    # discriminate between two findings.
    "possible", "violation", "violate", "violated", "finding", "findings",
    "issue", "issues", "bug", "bugs", "vulnerability", "risk", "severity",
    "critical", "high", "medium", "low", "info", "report", "reported",
    "submission", "submissions", "submit", "contest", "audit", "auditor",
    "warden", "judge", "scope", "known", "already", "acknowledged",
    "accepted", "intended", "team", "protocol", "acknowledge", "documented",
    "out", "excluded", "include", "included", "consider", "considered",
    # Structural and language vocabulary: names a kind of thing, not a
    # specific mechanism.
    "contract", "contracts", "function", "functions", "code", "line", "lines",
    "file", "files", "src", "lib", "test", "tests", "sol", "rs", "solidity",
    "rust", "anchor", "require", "assert", "revert", "constraint",
    "invariant", "guard", "guards", "check", "checks", "checked", "missing",
    "lack", "lacks", "lacking", "add", "adds", "added", "use", "uses", "used",
    "using", "call", "calls", "called", "calling", "value", "values",
    "amount", "amounts", "user", "users", "state", "storage", "memory",
    "public", "external", "internal", "private", "view", "pure", "returns",
    "return", "event", "events", "emit", "emits", "modifier", "modifiers",
    "struct", "enum", "mapping", "array", "uint", "uint256", "int", "bool",
    "bytes", "string", "true", "false", "null", "none", "zero", "one", "two",
    "first", "second", "last", "next", "previous", "current", "new", "old",
    "existing", "access", "bound", "bounds", "limit", "limits", "type",
    "types", "data", "logic", "implementation", "behavior", "behaviour",
}

# A path fragment like "src/Vault.sol" or "Vault.sol" is never a keyword.
_PATHLIKE = re.compile(r"[/\\.]|\.(?:sol|rs|md|json)$", re.IGNORECASE)


def _keywords(text: str) -> tuple[str, ...]:
    """Distinctive content words from an issue description.

    Paths, extensions and audit boilerplate are dropped. What survives is the
    vocabulary that actually identifies a specific finding: "reentrancy",
    "liquidation", "slippage", "unstake", "oracle", "twap".
    """
    # Strip path-like tokens before word extraction, so "src/Vault.sol" does
    # not contribute "src", "vault" and "sol" as three separate matches.
    cleaned = re.sub(r"\b[\w./-]*[/\\][\w./-]*\b", " ", text)
    cleaned = re.sub(r"\b\w+\.(?:sol|rs|md|json)\b", " ", cleaned, flags=re.IGNORECASE)

    words = re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", cleaned.lower())
    out: list[str] = []
    for w in words:
        if w in _BOILERPLATE or w in out:
            continue
        if _PATHLIKE.search(w):
            continue
        out.append(w)
    return tuple(out[:12])


def parse_known_issues(text: str, source: str = "README") -> list[KnownIssue]:
    """Pull the known-issues section out of a README's markdown."""
    issues: list[KnownIssue] = []

    # Find every known-issues heading and take the block up to the next heading.
    for m in _KNOWN_HEADINGS.finditer(text):
        start = m.end()
        nxt = _ANY_HEADING.search(text, start)
        block = text[start : nxt.start() if nxt else len(text)]

        for line in block.splitlines():
            bullet = _BULLET.match(line)
            if not bullet:
                continue
            body = bullet.group("text").strip()
            if not body:
                continue
            # A location like `src/Vault.sol:42` inside the bullet is a strong
            # signal, so pull it out separately.
            loc = re.search(r"`?([\w./-]+\.(?:sol|rs)):(\d+)`?", body)
            location = f"{loc.group(1)}:{loc.group(2)}" if loc else ""
            issues.append(
                KnownIssue(
                    text=body,
                    source=source,
                    location=location,
                    keywords=_keywords(body),
                )
            )

    return issues


def parse_known_issues_file(path: Path) -> list[KnownIssue]:
    """Parse a README or markdown file from disk."""
    text = path.read_text(encoding="utf-8", errors="replace")
    return parse_known_issues(text, source=path.name)


# --- Existing submissions -----------------------------------------------


@dataclass(frozen=True)
class Submission:
    """A finding someone already filed."""

    title: str
    location: str = ""
    severity: str = ""
    source: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "title": self.title,
            "location": self.location,
            "severity": self.severity,
            "source": self.source,
        }


def parse_submissions(data: object, source: str = "submissions") -> list[Submission]:
    """Parse a list of submissions from a JSON export.

    Accepts the shapes contest platforms actually emit: a bare list, or an
    object with a ``findings``/``submissions``/``issues`` key. Each entry needs
    at least a title; location and severity are used when present.
    """
    if isinstance(data, dict):
        for key in ("findings", "submissions", "issues", "reports"):
            if key in data and isinstance(data[key], list):
                data = data[key]
                break

    if not isinstance(data, list):
        return []

    out: list[Submission] = []
    for entry in data:
        if isinstance(entry, str):
            out.append(Submission(title=entry, source=source))
            continue
        if not isinstance(entry, dict):
            continue
        title = (
            entry.get("title")
            or entry.get("name")
            or entry.get("summary")
            or entry.get("issue")
            or ""
        )
        if not title:
            continue
        out.append(
            Submission(
                title=str(title),
                location=str(entry.get("location") or entry.get("file") or ""),
                severity=str(entry.get("severity") or entry.get("risk") or ""),
                source=source,
            )
        )
    return out


def parse_submissions_file(path: Path) -> list[Submission]:
    """Load submissions from a JSON file."""
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (json.JSONDecodeError, OSError):
        return []
    return parse_submissions(data, source=path.name)


# --- Matching ------------------------------------------------------------

# Two distinctive words in common, and they must be most of the shorter side.
# With boilerplate already stripped, this is a strong signal rather than noise.
_MIN_OVERLAP = 2
_MIN_RATIO = 0.6


def _overlap(a: tuple[str, ...], b: tuple[str, ...]) -> tuple[int, float]:
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return 0, 0.0
    shared = sa & sb
    return len(shared), len(shared) / min(len(sa), len(sb))


@dataclass
class Suppression:
    """A candidate that overlaps something already known."""

    candidate: Candidate
    reason: str
    matched: str
    source: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "title": self.candidate.title,
            "reason": self.reason,
            "matched": self.matched,
            "source": self.source,
        }


def _candidate_keywords(cand: Candidate) -> tuple[str, ...]:
    """Keywords for a candidate: its title plus the invariant it points at.

    The invariant expression is the useful part — "amount <= balances" says
    more about what the finding is than the generated title does.
    """
    parts = [cand.title]
    if cand.invariant is not None:
        parts.append(cand.invariant.expression)
        if cand.invariant.message:
            parts.append(cand.invariant.message)
        if cand.invariant.function:
            parts.append(cand.invariant.function)
    return _keywords(" ".join(parts))


def match_known_issues(
    candidates: list[Candidate],
    issues: list[KnownIssue],
) -> list[Suppression]:
    """Find candidates that overlap a known issue."""
    out: list[Suppression] = []

    for cand in candidates:
        ckw = _candidate_keywords(cand)
        cand_loc = cand.invariant.location if cand.invariant else ""
        for issue in issues:
            if cand_loc and issue.location and cand_loc == issue.location:
                out.append(
                    Suppression(
                        candidate=cand,
                        reason="same location as a known issue",
                        matched=issue.text,
                        source=issue.source,
                    )
                )
                break
            shared, ratio = _overlap(ckw, issue.keywords)
            if shared >= _MIN_OVERLAP and ratio >= _MIN_RATIO:
                out.append(
                    Suppression(
                        candidate=cand,
                        reason=f"{shared} shared keywords with a known issue",
                        matched=issue.text,
                        source=issue.source,
                    )
                )
                break

    return out


def match_submissions(
    candidates: list[Candidate],
    submissions: list[Submission],
) -> list[Suppression]:
    """Find candidates that overlap an already-filed submission."""
    out: list[Suppression] = []
    for cand in candidates:
        ckw = _candidate_keywords(cand)
        cand_loc = cand.invariant.location if cand.invariant else ""
        for sub in submissions:
            if cand_loc and sub.location and cand_loc == sub.location:
                out.append(
                    Suppression(
                        candidate=cand,
                        reason="same location as an existing submission",
                        matched=sub.title,
                        source=sub.source,
                    )
                )
                break
            shared, ratio = _overlap(ckw, _keywords(sub.title))
            if shared >= _MIN_OVERLAP and ratio >= _MIN_RATIO:
                out.append(
                    Suppression(
                        candidate=cand,
                        reason=f"{shared} shared keywords with an existing submission",
                        matched=sub.title,
                        source=sub.source,
                    )
                )
                break
    return out


def apply_suppressions(
    candidates: list[Candidate],
    suppressions: list[Suppression],
) -> list[Candidate]:
    """Mark suppressed candidates as KNOWN, in place, and return them.

    The candidate keeps its score breakdown; the status change is what drops it
    out of the actionable list, and the note records why so the report can show
    it under "Dropped" with a reason.
    """
    by_id = {id(s.candidate): s for s in suppressions}
    for cand in candidates:
        sup = by_id.get(id(cand))
        if sup is None:
            continue
        cand.status = Status.KNOWN
        note = f"suppressed: {sup.reason} ({sup.matched[:80]})"
        cand.notes = f"{cand.notes}; {note}" if cand.notes else note
    return candidates


def suppress(
    candidates: list[Candidate],
    issues: list[KnownIssue] | None = None,
    submissions: list[Submission] | None = None,
) -> list[Suppression]:
    """Match against both lists, apply, and return what was suppressed."""
    all_sups: list[Suppression] = []
    if issues:
        all_sups.extend(match_known_issues(candidates, issues))
    if submissions:
        all_sups.extend(match_submissions(candidates, submissions))
    apply_suppressions(candidates, all_sups)
    return all_sups
