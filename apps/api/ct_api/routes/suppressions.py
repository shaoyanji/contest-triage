"""/v1/suppressions — the org's learned known-issue list."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from contest_triage import parse_known_issues, parse_submissions

from .. import dal
from ..auth import Principal, require_principal
from ..db import get_db
from ..learning import keywords_for
from ..schemas import SuppressionCreate, SuppressionImport, SuppressionImportResult, SuppressionOut

router = APIRouter(prefix="/v1/suppressions", tags=["suppressions"])

MAX_IMPORT = 5_000


@router.get("", response_model=list[SuppressionOut])
def list_suppressions(principal: Principal = Depends(require_principal), db: Session = Depends(get_db)):
    return dal.list_suppressions(principal.org_id, db)


@router.post("", response_model=SuppressionOut, status_code=201)
def create_suppression(
    body: SuppressionCreate,
    response: Response,
    principal: Principal = Depends(require_principal),
    db: Session = Depends(get_db),
):
    rows, created = dal.add_suppressions(
        principal.org_id,
        db,
        [
            {
                "kind": body.kind,
                "text": body.text.strip(),
                "location": body.location.strip(),
                "keywords": keywords_for(body.text),
                "source": body.source,
            }
        ],
    )
    db.commit()
    if not created:
        response.status_code = 200
    return rows[0]


@router.post("/import", response_model=SuppressionImportResult)
def import_suppressions(
    body: SuppressionImport, principal: Principal = Depends(require_principal), db: Session = Depends(get_db)
):
    """Import a README's known-issues section and/or a submissions export.

    Parsing is the engine's: the same headings and JSON shapes the CLI's
    ``--known`` and ``--submissions`` accept.
    """
    if body.readme is None and body.submissions is None:
        raise HTTPException(422, "provide readme (markdown) and/or submissions (JSON)")
    entries: list[dict] = []
    if body.readme:
        for issue in parse_known_issues(body.readme, source=body.source):
            entries.append(
                {"kind": "known_issue", "text": issue.text, "location": issue.location,
                 "keywords": list(issue.keywords), "source": issue.source}
            )
    if body.submissions is not None:
        for sub in parse_submissions(body.submissions, source=body.source):
            entries.append(
                {"kind": "submission", "text": sub.title, "location": sub.location,
                 "keywords": keywords_for(sub.title), "source": sub.source}
            )
    if len(entries) > MAX_IMPORT:
        raise HTTPException(413, f"at most {MAX_IMPORT} suppressions per import")
    rows, created = dal.add_suppressions(principal.org_id, db, entries)
    db.commit()
    return SuppressionImportResult(
        parsed=len(entries), created=created, suppressions=[SuppressionOut.model_validate(r) for r in rows]
    )


@router.delete("/{suppression_id}", status_code=204)
def delete_suppression(
    suppression_id: uuid.UUID, principal: Principal = Depends(require_principal), db: Session = Depends(get_db)
):
    if not dal.delete_suppression(principal.org_id, db, suppression_id):
        raise HTTPException(404, "suppression not found")
    db.commit()
    return Response(status_code=204)
