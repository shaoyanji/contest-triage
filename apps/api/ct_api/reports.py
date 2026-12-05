"""The bridge between database rows and engine objects.

Reports are rendered by the engine's own renderer, never a reimplementation,
so the CLI and the cloud can never disagree about what a report looks like.
Scores are the ones stored at scan time: a later change to the scoring model
must not silently rewrite an old report.
"""

from __future__ import annotations

from collections.abc import Sequence

from contest_triage import Candidate, Invariant, InvariantKind, Severity, Status, TriageReport

from .models import CandidateRow, InvariantRow, Scan

STATUS_VALUES = tuple(s.value for s in Status)
SEVERITY_VALUES = tuple(s.value for s in Severity)


class StoredCandidate(Candidate):
    """A candidate whose score is the one persisted with it."""

    _stored: tuple[float, list[tuple[str, float]]] | None = None

    def score(self) -> tuple[float, list[tuple[str, float]]]:
        if self._stored is not None:
            return self._stored
        return super().score()


def invariant_from_row(row: InvariantRow) -> Invariant:
    return Invariant(
        expression=row.expression,
        kind=InvariantKind(row.kind),
        file=row.file,
        line=row.line,
        function=row.function,
        message=row.message,
        column=row.column,
        contract=row.contract,
        source=row.source,
        raw=row.raw,
    )


def candidate_from_row(row: CandidateRow, invariant: Invariant | None) -> StoredCandidate:
    cand = StoredCandidate(
        title=row.title,
        invariant=invariant,
        severity=Severity(row.severity),
        status=Status(row.status),
        difficulty=row.difficulty,
        confidence=row.confidence,
        privileged=row.privileged,
        conditional=row.conditional,
        regression=row.regression,
        unguarded=row.unguarded,
        notes=row.notes,
        poc=row.poc_content,
    )
    parts = [(p["reason"], float(p["points"])) for p in (row.score_breakdown or [])]
    cand._stored = (round(sum(v for _, v in parts), 2), parts)
    return cand


def build_report(
    scan: Scan, invariants: Sequence[InvariantRow], candidates: Sequence[CandidateRow]
) -> TriageReport:
    by_id = {row.id: invariant_from_row(row) for row in invariants}
    return TriageReport(
        scope_name=scan.source_name or str(scan.id),
        candidates=[candidate_from_row(c, by_id.get(c.invariant_id)) for c in candidates],
        invariants=[by_id[row.id] for row in invariants],
        backends=dict(scan.backends or {}),
        suppressions=list(scan.suppressions_applied or []),
    )


def candidate_fields(cand: Candidate) -> dict:
    """Columns for a candidate row, straight from the engine's ``to_dict``."""
    d = cand.to_dict()
    return {
        "title": d["title"],
        "severity": d["severity"],
        "status": d["status"],
        "score": d["score"],
        "score_breakdown": d["score_breakdown"],
        "confidence": d["confidence"],
        "difficulty": d["difficulty"],
        "privileged": d["privileged"],
        "conditional": d["conditional"],
        "regression": d["regression"],
        "unguarded": d["unguarded"],
        "documented": d["documented"],
        "notes": d["notes"],
        "poc_content": cand.poc or "",
    }


def _status_terms(status: Status) -> list[tuple[str, float]]:
    """The score terms the engine attaches for a status, and nothing else."""
    _, base = Candidate(title="", status=Status.NEW).score()
    _, parts = Candidate(title="", status=status).score()
    return [p for p in parts if p not in base]


_ALL_STATUS_REASONS = {r for s in Status for r, _ in _status_terms(s)}


def rescore_for_status(breakdown: list[dict], status: Status) -> tuple[float, list[dict]]:
    """Swap the status term in a stored breakdown, keeping every other term.

    The evidence terms are what the scan measured and stay frozen; the status
    term is the auditor's verdict and has to follow it.
    """
    kept = [p for p in breakdown if p["reason"] not in _ALL_STATUS_REASONS]
    new = kept + [{"reason": r, "points": round(v, 2)} for r, v in _status_terms(status)]
    return round(sum(float(p["points"]) for p in new), 2), new


def rescore_for_poc(breakdown: list[dict]) -> tuple[float, list[dict]]:
    """Add the engine's PoC term to a stored breakdown, if absent."""
    _, with_poc = Candidate(title="", poc="x").score()
    _, without = Candidate(title="").score()
    terms = [p for p in with_poc if p not in without]
    reasons = {p["reason"] for p in breakdown}
    new = list(breakdown) + [
        {"reason": r, "points": round(v, 2)} for r, v in terms if r not in reasons
    ]
    return round(sum(float(p["points"]) for p in new), 2), new
