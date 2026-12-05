"""/v1/scans and /v1/candidates."""

from __future__ import annotations

import hashlib
import json
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from contest_triage import Language, Status
from contest_triage.poc import generate

from .. import dal, errors
from ..auth import Principal, require_principal
from ..billing import enforce_scan_allowed
from ..db import get_db
from ..errors import ScanError
from ..models import CandidateRow, Scan
from ..queue import ScanQueue, get_queue
from ..reports import build_report, candidate_from_row, invariant_from_row, rescore_for_poc, rescore_for_status
from ..schemas import (
    CandidateOut,
    CandidatePatch,
    InvariantOut,
    PocOut,
    PocRequest,
    ScanAccepted,
    ScanCreate,
    ScanOut,
)
from ..settings import get_settings
from ..sources import parse_repo_url, validate_ref

router = APIRouter(prefix="/v1", tags=["scans"])

UPLOAD_SUFFIXES = (".tar.gz", ".tgz", ".tar", ".zip")


def _scan_out(scan: Scan) -> ScanOut:
    out = ScanOut.model_validate(scan)
    out.report_url = f"/v1/scans/{scan.id}/report"
    return out


def _accepted(scan: Scan, response: Response, replayed: bool = False) -> ScanAccepted:
    url = f"/v1/scans/{scan.id}"
    response.status_code = 202
    response.headers["Location"] = url
    if replayed:
        response.headers["Idempotent-Replayed"] = "true"
    return ScanAccepted(id=scan.id, status=scan.status, status_url=url)


def _get_scan_or_404(principal: Principal, db: Session, scan_id: uuid.UUID) -> Scan:
    scan = dal.get_scan(principal.org_id, db, scan_id)
    if scan is None:
        raise HTTPException(404, "scan not found")
    return scan


def _complete_or_409(scan: Scan) -> None:
    if scan.status != "complete":
        raise HTTPException(
            409,
            detail={"message": f"scan is {scan.status}", "status": scan.status, "error_code": scan.error_code},
        )


async def _parse_create(request: Request) -> tuple[ScanCreate | None, tuple[str, bytes] | None, dict]:
    """JSON body for a repo URL, or multipart with an archive in ``file``."""
    ctype = request.headers.get("content-type", "")
    settings = get_settings()
    if ctype.startswith("multipart/form-data"):
        limit = settings.max_upload_mb * 1024 * 1024
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > limit + 64 * 1024:
            raise HTTPException(413, f"upload exceeds {settings.max_upload_mb} MB")
        form = await request.form(max_files=1, max_fields=10)
        upload = form.get("file")
        if upload is None or isinstance(upload, str):
            raise HTTPException(422, "multipart scans need a 'file' field with a .tar.gz, .tar or .zip archive")
        name = (upload.filename or "upload").rsplit("/", 1)[-1][:200]
        if not name.lower().endswith(UPLOAD_SUFFIXES):
            raise HTTPException(422, "archive must be .tar.gz, .tgz, .tar or .zip")
        content = await upload.read(limit + 1)
        if len(content) > limit:
            raise HTTPException(413, f"upload exceeds {settings.max_upload_mb} MB")
        fields = {
            k: str(form.get(k))
            for k in ("base_scan_id", "llm", "comments", "unguarded")
            if form.get(k) is not None
        }
        return None, (name, content), fields
    try:
        body = ScanCreate.model_validate(await request.json())
    except ValueError as exc:
        raise HTTPException(422, f"invalid body: {exc}") from exc
    return body, None, {}


def _flag(fields: dict, key: str, default: bool) -> bool:
    if key not in fields:
        return default
    return fields[key].strip().lower() in ("1", "true", "yes", "on")


def _enqueue(queue: ScanQueue, db: Session, scan: Scan) -> None:
    # Reset before enqueueing: the worker may pick the job up immediately.
    if scan.status != "queued":
        scan.status = "queued"
        scan.error_code = scan.error = None
        db.commit()
    try:
        queue.enqueue_scan(scan.id)
    except Exception as exc:
        db.refresh(scan)
        scan.status = "failed"
        scan.error_code = errors.QUEUE_UNAVAILABLE
        scan.error = f"could not enqueue scan: {exc.__class__.__name__}"
        db.commit()
        raise HTTPException(503, "scan queue unavailable; retry with the same Idempotency-Key") from exc


@router.post("/scans", status_code=202, response_model=ScanAccepted)
async def create_scan(
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(default=None, max_length=200),
    principal: Principal = Depends(require_principal),
    db: Session = Depends(get_db),
    queue: ScanQueue = Depends(get_queue),
) -> ScanAccepted:
    body, upload, fields = await _parse_create(request)

    if body is not None:
        try:
            repo_ref = parse_repo_url(body.repo_url)
            ref = validate_ref(body.ref)
        except ScanError as exc:
            raise HTTPException(422, detail=exc.to_dict()) from exc
        options = {"llm": body.llm, "comments": body.comments, "unguarded": body.unguarded}
        base_scan_id = body.base_scan_id
        fingerprint = {"repo": repo_ref.full_name.lower(), "ref": ref, "base": str(base_scan_id or ""), **options}
    else:
        assert upload is not None
        repo_ref, ref = None, ""
        options = {
            "llm": _flag(fields, "llm", False),
            "comments": _flag(fields, "comments", True),
            "unguarded": _flag(fields, "unguarded", True),
        }
        try:
            base_scan_id = uuid.UUID(fields["base_scan_id"]) if fields.get("base_scan_id") else None
        except ValueError as exc:
            raise HTTPException(422, "base_scan_id must be a UUID") from exc
        fingerprint = {"upload": hashlib.sha256(upload[1]).hexdigest(), "base": str(base_scan_id or ""), **options}

    request_hash = hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()

    if idempotency_key:
        existing = dal.get_scan_by_idempotency_key(principal.org_id, db, idempotency_key)
        if existing is not None:
            if existing.request_hash != request_hash:
                raise HTTPException(422, "Idempotency-Key was already used with a different request")
            if existing.status == "failed" and existing.error_code == errors.QUEUE_UNAVAILABLE:
                _enqueue(queue, db, existing)
            return _accepted(existing, response, replayed=True)

    if base_scan_id is not None:
        base = dal.get_scan(principal.org_id, db, base_scan_id)
        if base is None:
            raise HTTPException(404, "base scan not found")
        if base.status != "complete" or base.source_kind != "git":
            raise HTTPException(422, "base scan must be a complete repository scan")

    org = dal.get_org(principal.org_id, db)
    enforce_scan_allowed(org, db, llm=options["llm"])

    if repo_ref is not None:
        repo = dal.get_or_create_repo(principal.org_id, db, provider=repo_ref.provider, full_name=repo_ref.full_name)
        scan = dal.create_scan(
            principal.org_id,
            db,
            repo_id=repo.id,
            base_scan_id=base_scan_id,
            status="queued",
            source_kind="git",
            source_name=repo_ref.full_name + (f"@{ref}" if ref else ""),
            repo_url=repo_ref.html_url,
            ref=ref,
            options=options,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )
    else:
        assert upload is not None
        scan = dal.create_scan(
            principal.org_id,
            db,
            base_scan_id=base_scan_id,
            status="queued",
            source_kind="upload",
            source_name=upload[0],
            options=options,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )
        dal.save_upload(principal.org_id, db, scan.id, upload[0], upload[1])

    try:
        db.commit()
    except Exception:
        db.rollback()
        # A concurrent request with the same key won the race; replay it.
        if idempotency_key:
            existing = dal.get_scan_by_idempotency_key(principal.org_id, db, idempotency_key)
            if existing is not None and existing.request_hash == request_hash:
                return _accepted(existing, response, replayed=True)
        raise

    _enqueue(queue, db, scan)
    return _accepted(scan, response)


@router.get("/scans", response_model=list[ScanOut])
def list_scans(
    repo_id: uuid.UUID | None = None,
    status: str | None = Query(default=None, pattern="^(queued|running|complete|failed)$"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    principal: Principal = Depends(require_principal),
    db: Session = Depends(get_db),
) -> list[ScanOut]:
    rows = dal.list_scans(principal.org_id, db, repo_id=repo_id, status=status, limit=limit, offset=offset)
    return [_scan_out(s) for s in rows]


@router.get("/scans/{scan_id}", response_model=ScanOut)
def get_scan(
    scan_id: uuid.UUID, principal: Principal = Depends(require_principal), db: Session = Depends(get_db)
) -> ScanOut:
    return _scan_out(_get_scan_or_404(principal, db, scan_id))


def _report(principal: Principal, db: Session, scan: Scan):
    invs = dal.list_invariants(principal.org_id, db, scan.id)
    cands = dal.list_candidates(principal.org_id, db, scan.id)
    return build_report(scan, invs, cands)


@router.get("/scans/{scan_id}/report", response_class=PlainTextResponse)
def get_report_markdown(
    scan_id: uuid.UUID, principal: Principal = Depends(require_principal), db: Session = Depends(get_db)
) -> PlainTextResponse:
    scan = _get_scan_or_404(principal, db, scan_id)
    _complete_or_409(scan)
    md = _report(principal, db, scan).to_markdown()
    return PlainTextResponse(md, media_type="text/markdown; charset=utf-8")


@router.get("/scans/{scan_id}/report.json")
def get_report_json(
    scan_id: uuid.UUID, principal: Principal = Depends(require_principal), db: Session = Depends(get_db)
) -> dict:
    scan = _get_scan_or_404(principal, db, scan_id)
    _complete_or_409(scan)
    out = _report(principal, db, scan).to_dict()
    if scan.llm is not None:
        out["llm"] = scan.llm
    if scan.diff is not None:
        out["diff"] = scan.diff
    out["scan"] = _scan_out(scan).model_dump(mode="json")
    return out


def _candidate_out(row: CandidateRow, inv_rows: dict, rank: int = 0) -> CandidateOut:
    out = CandidateOut.model_validate(row)
    out.rank = rank
    out.has_poc = bool(row.poc_content)
    inv = inv_rows.get(row.invariant_id) if row.invariant_id else None
    if inv is not None:
        out.invariant = InvariantOut.model_validate(inv)
        out.location = f"{inv.file}:{inv.line}"
    elif row.unguarded and row.notes:
        out.location = row.notes.split(";")[0]
    return out


@router.get("/scans/{scan_id}/candidates", response_model=list[CandidateOut])
def list_candidates(
    scan_id: uuid.UUID,
    status: str | None = None,
    principal: Principal = Depends(require_principal),
    db: Session = Depends(get_db),
) -> list[CandidateOut]:
    scan = _get_scan_or_404(principal, db, scan_id)
    inv_rows = {i.id: i for i in dal.list_invariants(principal.org_id, db, scan.id)}
    rows = dal.list_candidates(principal.org_id, db, scan.id, status=status)
    return [_candidate_out(r, inv_rows, n) for n, r in enumerate(rows, 1)]


@router.get("/candidates/{candidate_id}", response_model=CandidateOut)
def get_candidate(
    candidate_id: uuid.UUID, principal: Principal = Depends(require_principal), db: Session = Depends(get_db)
) -> CandidateOut:
    row = dal.get_candidate(principal.org_id, db, candidate_id)
    if row is None:
        raise HTTPException(404, "candidate not found")
    inv = dal.get_invariant(principal.org_id, db, row.invariant_id) if row.invariant_id else None
    return _candidate_out(row, {inv.id: inv} if inv else {})


@router.patch("/candidates/{candidate_id}", response_model=CandidateOut)
def patch_candidate(
    candidate_id: uuid.UUID,
    body: CandidatePatch,
    principal: Principal = Depends(require_principal),
    db: Session = Depends(get_db),
) -> CandidateOut:
    from ..learning import learn_from_candidate

    row = dal.get_candidate(principal.org_id, db, candidate_id)
    if row is None:
        raise HTTPException(404, "candidate not found")
    inv = dal.get_invariant(principal.org_id, db, row.invariant_id) if row.invariant_id else None

    if body.notes is not None:
        row.notes = body.notes
    if body.severity is not None and body.severity != row.severity:
        # Severity is an input to the evidence terms, so changing it is a
        # deliberate rescore by the auditor, done with the current engine.
        row.severity = body.severity
        cand = candidate_from_row(row, invariant_from_row(inv) if inv else None)
        cand._stored = None
        total, parts = cand.score()
        row.score = total
        row.score_breakdown = [{"reason": r, "points": round(p, 2)} for r, p in parts]
    if body.status is not None and body.status != row.status:
        row.status = body.status
        row.score, row.score_breakdown = rescore_for_status(row.score_breakdown, Status(body.status))
        if body.status == "known":
            learn_from_candidate(principal.org_id, db, row, inv)

    scan = dal.get_scan(principal.org_id, db, row.scan_id)
    if scan is not None:
        cands = dal.list_candidates(principal.org_id, db, scan.id)
        scan.actionable_count = sum(1 for c in cands if c.status in ("new", "investigating", "confirmed"))
    db.commit()
    return _candidate_out(row, {inv.id: inv} if inv else {})


@router.post("/scans/{scan_id}/poc", response_model=PocOut)
def create_poc(
    scan_id: uuid.UUID,
    body: PocRequest,
    principal: Principal = Depends(require_principal),
    db: Session = Depends(get_db),
) -> PocOut:
    scan = _get_scan_or_404(principal, db, scan_id)
    _complete_or_409(scan)
    row = dal.get_candidate(principal.org_id, db, body.candidate_id)
    if row is None or row.scan_id != scan.id:
        raise HTTPException(404, "candidate not found in this scan")
    inv_row = dal.get_invariant(principal.org_id, db, row.invariant_id) if row.invariant_id else None
    inv = invariant_from_row(inv_row) if inv_row else None

    if body.language:
        language = Language(body.language)
    elif inv is not None and inv.file.endswith(".rs"):
        language = Language.RUST
    else:
        language = Language.SOLIDITY

    poc = generate(candidate_from_row(row, inv), language, contract=body.contract)
    if not row.poc_content:
        row.score, row.score_breakdown = rescore_for_poc(row.score_breakdown)
    row.poc_content = poc.content
    row.poc_path = poc.filename
    db.commit()
    return PocOut(
        candidate_id=row.id,
        filename=poc.filename,
        language=poc.language.value,
        content=poc.content,
        candidate=_candidate_out(row, {inv_row.id: inv_row} if inv_row else {}),
    )


@router.get("/scans/{scan_id}/diff")
def get_diff(
    scan_id: uuid.UUID,
    format: str = Query(default="json", pattern="^(json|markdown)$"),
    principal: Principal = Depends(require_principal),
    db: Session = Depends(get_db),
):
    scan = _get_scan_or_404(principal, db, scan_id)
    if scan.base_scan_id is None:
        raise HTTPException(404, "scan has no base_scan_id")
    _complete_or_409(scan)
    if scan.diff is None:
        raise HTTPException(404, "no diff was produced for this scan")
    if format == "markdown":
        return PlainTextResponse(scan.diff_markdown or "", media_type="text/markdown; charset=utf-8")
    return {"base_scan_id": str(scan.base_scan_id), **scan.diff}


_ = errors  # imported for callers that want the codes alongside the router
