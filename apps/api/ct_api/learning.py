"""The compounding loop: what an org marks as known, it never reads again.

Suppressions are org-scoped rows. The worker loads the org's suppressions into
the engine's ``KnownIssue`` / ``Submission`` types and lets the engine's own
conservative matcher decide, so the cloud and the CLI suppress identically.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy.orm import Session

from contest_triage import KnownIssue, Submission
from contest_triage.known import _keywords

from . import dal
from .models import CandidateRow, InvariantRow, SuppressionRow


def keywords_for(text: str) -> list[str]:
    return list(_keywords(text))


def learn_from_candidate(
    org_id: uuid.UUID, db: Session, cand: CandidateRow, inv: InvariantRow | None
) -> SuppressionRow:
    """Turn a candidate the auditor marked ``known`` into an org suppression.

    The text is the candidate's title plus the invariant's expression and
    message, which is exactly what the engine matches candidates on. The
    location is kept, but in another contest it will rarely match, so the
    keywords are what make the suppression travel.
    """
    parts = [cand.title]
    if inv is not None:
        parts.append(inv.expression)
        if inv.message:
            parts.append(inv.message)
        if inv.function:
            parts.append(inv.function)
    text = " — ".join(p for p in parts if p)
    location = f"{inv.file}:{inv.line}" if inv is not None else ""
    rows, _ = dal.add_suppressions(
        org_id,
        db,
        [
            {
                "kind": "known_issue",
                "text": text,
                "location": location,
                "keywords": keywords_for(text),
                "source": f"candidate:{cand.id}",
            }
        ],
    )
    return rows[0]


def to_engine(rows: Sequence[SuppressionRow]) -> tuple[list[KnownIssue], list[Submission]]:
    issues: list[KnownIssue] = []
    subs: list[Submission] = []
    for r in rows:
        if r.kind == "submission":
            subs.append(Submission(title=r.text, location=r.location, source=r.source or "org"))
        else:
            issues.append(
                KnownIssue(
                    text=r.text,
                    source=r.source or "org",
                    location=r.location,
                    keywords=tuple(r.keywords or _keywords(r.text)),
                )
            )
    return issues, subs


def engine_payload(rows: Sequence[SuppressionRow]) -> dict:
    """A JSON-safe form of an org's suppressions, for the scan subprocess."""
    issues, subs = to_engine(rows)
    return {
        "known_issues": [i.to_dict() for i in issues],
        "submissions": [s.to_dict() for s in subs],
    }
