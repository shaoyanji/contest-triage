"""The RQ job: one scan, start to finish.

Idempotent on retry. The scan id is the natural key: results are replaced
(delete-then-insert) in the same transaction that flips the status to
``complete``, so a worker that dies mid-scan leaves a ``running`` scan with no
partial results visible as complete, and re-running the job converges on the
same rows.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import uuid
from pathlib import Path

from ct_api import dal, errors, system
from ct_api import stripe_billing
from ct_api.billing import llm_limit_for
from ct_api.db import get_engine, get_sessionmaker
from ct_api.learning import engine_payload
from ct_api.models import Org, Scan, utcnow
from ct_api.plans import get_plan
from ct_api.settings import get_settings
from ct_api.sources import parse_repo_url

from .runner import run_isolated

log = logging.getLogger("ct_worker")

# Tests replace this to run the engine in-process.
RUNNER = run_isolated


def _fail(db, scan: Scan, code: str, message: str) -> None:
    db.rollback()
    scan = db.get(Scan, scan.id)
    scan.status = "failed"
    scan.error_code = code
    scan.error = message
    scan.finished_at = utcnow()
    db.commit()
    log.info("scan %s failed: %s %s", scan.id, code, message)


def _token_for(org_id: uuid.UUID, db, owner: str) -> str:
    """A short-lived installation token if the org installed the App on ``owner``."""
    settings = get_settings()
    inst = dal.get_installation_for_owner(org_id, db, owner)
    if inst is not None and settings.github_app_id:
        from ct_api.github_app import installation_token

        return installation_token(inst.installation_id).token
    return settings.github_token


def build_job(db, scan: Scan, workdir: Path) -> dict:
    settings = get_settings()
    org = dal.get_org(scan.org_id, db)
    plan = get_plan(org.plan)
    job: dict = {
        "scan_id": str(scan.id),
        "workdir": str(workdir),
        "source_kind": scan.source_kind,
        "source_name": scan.source_name,
        "options": dict(scan.options or {}),
        "llm_limit": llm_limit_for(org),
        "model": settings.llm_model,
        "allow_private": plan.private_repos,
        "github_api_url": settings.github_api_url,
        "suppressions": engine_payload(dal.list_suppressions(scan.org_id, db)),
        "limits": {
            "max_repo_size_mb": settings.max_repo_size_mb,
            "max_repo_files": settings.max_repo_files,
            "clone_timeout_seconds": settings.clone_timeout_seconds,
            "max_scan_files_in_scope": settings.max_scan_files_in_scope,
        },
    }
    if scan.source_kind == "git":
        repo = parse_repo_url(scan.repo_url)
        job["repo"] = {"provider": repo.provider, "owner": repo.owner, "name": repo.name}
        job["ref"] = scan.ref
        job["token"] = _token_for(scan.org_id, db, repo.owner)
    else:
        upload = dal.get_upload(scan.org_id, db, scan.id)
        if upload is None:
            raise errors.ScanError(errors.UPLOAD_INVALID, "upload is missing; it may already have been scanned")
        (workdir / "upload.bin").write_bytes(upload.content)
        job["upload_name"] = upload.filename
    if scan.base_scan_id is not None:
        base = dal.get_scan(scan.org_id, db, scan.base_scan_id)
        if base is None or base.source_kind != "git" or not base.commit_sha:
            raise errors.ScanError(errors.UNSUPPORTED_SOURCE, "base scan is missing or has no commit to diff against")
        brepo = parse_repo_url(base.repo_url)
        job["base"] = {
            "repo": {"provider": brepo.provider, "owner": brepo.owner, "name": brepo.name},
            "commit_sha": base.commit_sha,
            "name": base.source_name,
            "token": _token_for(scan.org_id, db, brepo.owner),
        }
    return job


def persist(db, scan: Scan, result: dict) -> None:
    """Replace the scan's results and mark it complete, in one transaction."""
    org_id = scan.org_id
    dal.replace_scan_results(org_id, db, scan.id, result["invariants"], result["candidates"])
    meta = result.get("meta", {})
    if meta.get("commit_sha"):
        scan.commit_sha = meta["commit_sha"]
    if scan.repo_id is not None and meta:
        repo = dal.get_repo(org_id, db, scan.repo_id)
        if repo is not None:
            repo.private = bool(meta.get("private"))
            repo.default_branch = meta.get("default_branch") or repo.default_branch
    scan.backends = result["backends"]
    scan.backend = ", ".join(f"{k}: {v}" for k, v in result["backends"].items())
    scan.file_count = result["file_count"]
    scan.invariant_count = len(result["invariants"])
    scan.candidate_count = len(result["candidates"])
    scan.actionable_count = result["actionable"]
    scan.suppressions_applied = result["suppressions"]
    scan.diff = result["diff"]
    scan.diff_markdown = result["diff_markdown"]
    scan.llm = result["llm"]
    scan.error = scan.error_code = None
    # Usage is replaced too, so a retried scan is billed once.
    dal.delete_usage_for_scan(org_id, db, scan.id, "scan")
    dal.delete_usage_for_scan(org_id, db, scan.id, "llm_invariants")
    dal.record_usage(org_id, db, "scan", 1, scan.id)
    if result.get("llm_invariants"):
        dal.record_usage(org_id, db, "llm_invariants", int(result["llm_invariants"]), scan.id)
        org = db.get(Org, org_id)
        if org is not None:
            stripe_billing.report_llm_usage(org, int(result["llm_invariants"]), scan.id)
    if scan.source_kind == "upload":
        dal.delete_upload(org_id, db, scan.id)
    scan.status = "complete"
    scan.finished_at = utcnow()


def run_scan(scan_id: str) -> str:
    settings = get_settings()
    # RQ forks a work horse per job; connections pooled in the parent (the
    # reaper uses them) must not be shared with the child.
    get_engine().dispose(close=False)
    db = get_sessionmaker()()
    workdir: Path | None = None
    try:
        scan = system.load_scan_for_worker(db, uuid.UUID(scan_id))
        if scan is None:
            return "missing"
        if scan.status == "complete":
            return "already-complete"
        scan.status = "running"
        scan.started_at = utcnow()
        scan.finished_at = None
        db.commit()

        scratch = Path(settings.scratch_dir) if settings.scratch_dir else None
        if scratch is not None:
            scratch.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix=f"ct-scan-{scan.id}-", dir=scratch))
        try:
            job = build_job(db, scan, workdir)
        except errors.ScanError as exc:
            _fail(db, scan, exc.code, exc.message)
            return "failed"
        db.commit()

        outcome = RUNNER(job, settings.scan_timeout_seconds, settings.scan_memory_limit_mb)
        if not outcome.ok:
            _fail(db, scan, outcome.error["code"], outcome.error["message"])
            return "failed"
        try:
            persist(db, scan, outcome.result)
            db.commit()
        except Exception as exc:
            log.exception("persist failed for scan %s", scan_id)
            _fail(db, scan, errors.ENGINE_ERROR, f"could not save results: {exc.__class__.__name__}")
            return "failed"
        return "complete"
    finally:
        db.close()
        if workdir is not None:
            shutil.rmtree(workdir, ignore_errors=True)


def reap_stale(grace_seconds: int = 300) -> int:
    """Fail scans whose worker died. Their job can be re-enqueued safely."""
    from datetime import timedelta

    settings = get_settings()
    db = get_sessionmaker()()
    try:
        cutoff = utcnow() - timedelta(seconds=settings.scan_timeout_seconds + grace_seconds)
        stale = system.stale_running_scans(db, cutoff)
        for scan in stale:
            scan.status = "failed"
            scan.error_code = errors.WORKER_LOST
            scan.error = "the worker running this scan stopped responding"
            scan.finished_at = utcnow()
        db.commit()
        return len(stale)
    finally:
        db.close()
