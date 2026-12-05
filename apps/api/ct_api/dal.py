"""Tenant-scoped data access.

Every function here takes ``org_id`` as its first, required argument and
filters on it. There is no ambient org: a call site that forgets the org does
not compile into a query, it raises. Lookups that are legitimately unscoped
(resolving an API key, the worker loading a job by id, webhooks) live in
``ct_api.system`` so they are easy to audit.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .models import (
    ApiKey,
    CandidateRow,
    GithubInstallation,
    InvariantRow,
    Org,
    Repo,
    Scan,
    ScanUpload,
    SuppressionRow,
    UsageEvent,
    utcnow,
)

API_KEY_PREFIX = "ct_live_"


class OrgRequired(TypeError):
    """Raised when a data-access call is made without a real org id."""


def _org(org_id: object) -> uuid.UUID:
    if isinstance(org_id, uuid.UUID):
        return org_id
    raise OrgRequired(f"org_id must be a UUID, got {type(org_id).__name__}")


# --- Orgs -----------------------------------------------------------------


def get_org(org_id: uuid.UUID, db: Session) -> Org:
    org = db.get(Org, _org(org_id))
    if org is None:
        raise LookupError("org not found")
    return org


# --- Repos ----------------------------------------------------------------


def get_or_create_repo(
    org_id: uuid.UUID,
    db: Session,
    *,
    provider: str,
    full_name: str,
    private: bool = False,
    default_branch: str = "",
    installation_id: int | None = None,
) -> Repo:
    org_id = _org(org_id)
    repo = db.scalar(
        select(Repo).where(
            Repo.org_id == org_id, Repo.provider == provider, Repo.full_name == full_name
        )
    )
    if repo is None:
        repo = Repo(org_id=org_id, provider=provider, full_name=full_name)
        db.add(repo)
    repo.private = private or repo.private
    if default_branch:
        repo.default_branch = default_branch
    if installation_id is not None:
        repo.installation_id = installation_id
    db.flush()
    return repo


def get_repo(org_id: uuid.UUID, db: Session, repo_id: uuid.UUID) -> Repo | None:
    return db.scalar(select(Repo).where(Repo.org_id == _org(org_id), Repo.id == repo_id))


def list_repos(org_id: uuid.UUID, db: Session) -> Sequence[Repo]:
    return db.scalars(
        select(Repo).where(Repo.org_id == _org(org_id)).order_by(Repo.full_name)
    ).all()


# --- Scans ----------------------------------------------------------------


def create_scan(org_id: uuid.UUID, db: Session, **fields: object) -> Scan:
    scan = Scan(org_id=_org(org_id), **fields)
    db.add(scan)
    db.flush()
    return scan


def get_scan(org_id: uuid.UUID, db: Session, scan_id: uuid.UUID) -> Scan | None:
    return db.scalar(select(Scan).where(Scan.org_id == _org(org_id), Scan.id == scan_id))


def get_scan_by_idempotency_key(org_id: uuid.UUID, db: Session, key: str) -> Scan | None:
    return db.scalar(
        select(Scan).where(Scan.org_id == _org(org_id), Scan.idempotency_key == key)
    )


def list_scans(
    org_id: uuid.UUID,
    db: Session,
    *,
    repo_id: uuid.UUID | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> Sequence[Scan]:
    q = select(Scan).where(Scan.org_id == _org(org_id))
    if repo_id is not None:
        q = q.where(Scan.repo_id == repo_id)
    if status is not None:
        q = q.where(Scan.status == status)
    q = q.order_by(Scan.created_at.desc()).limit(limit).offset(offset)
    return db.scalars(q).all()


def count_scans_since(org_id: uuid.UUID, db: Session, since: datetime) -> int:
    return db.scalar(
        select(func.count(Scan.id)).where(
            Scan.org_id == _org(org_id), Scan.created_at >= since, Scan.status != "failed"
        )
    ) or 0


def replace_scan_results(
    org_id: uuid.UUID,
    db: Session,
    scan_id: uuid.UUID,
    invariants: Sequence[dict],
    candidates: Sequence[dict],
) -> tuple[list[InvariantRow], list[CandidateRow]]:
    """Delete-then-insert a scan's results.

    Runs inside the caller's transaction, so a retry after a crash replaces
    whatever a half-finished attempt left rather than appending to it. Each
    candidate dict may carry ``invariant_index`` pointing into ``invariants``.
    """
    org_id = _org(org_id)
    db.execute(delete(CandidateRow).where(CandidateRow.org_id == org_id, CandidateRow.scan_id == scan_id))
    db.execute(delete(InvariantRow).where(InvariantRow.org_id == org_id, InvariantRow.scan_id == scan_id))

    inv_rows: list[InvariantRow] = []
    for n, inv in enumerate(invariants):
        row = InvariantRow(id=uuid.uuid4(), org_id=org_id, scan_id=scan_id, ordinal=n, **inv)
        inv_rows.append(row)
    db.add_all(inv_rows)
    # No ORM relationship orders these inserts, so flush parents first.
    db.flush()

    cand_rows: list[CandidateRow] = []
    for cand in candidates:
        data = dict(cand)
        idx = data.pop("invariant_index", None)
        invariant_id = inv_rows[idx].id if idx is not None else None
        cand_rows.append(
            CandidateRow(org_id=org_id, scan_id=scan_id, invariant_id=invariant_id, **data)
        )
    db.add_all(cand_rows)
    db.flush()
    return inv_rows, cand_rows


# --- Invariants and candidates ---------------------------------------------


def list_invariants(org_id: uuid.UUID, db: Session, scan_id: uuid.UUID) -> Sequence[InvariantRow]:
    return db.scalars(
        select(InvariantRow)
        .where(InvariantRow.org_id == _org(org_id), InvariantRow.scan_id == scan_id)
        .order_by(InvariantRow.ordinal)
    ).all()


def get_invariant(org_id: uuid.UUID, db: Session, invariant_id: uuid.UUID) -> InvariantRow | None:
    return db.scalar(
        select(InvariantRow).where(InvariantRow.org_id == _org(org_id), InvariantRow.id == invariant_id)
    )


def list_candidates(
    org_id: uuid.UUID, db: Session, scan_id: uuid.UUID, *, status: str | None = None
) -> Sequence[CandidateRow]:
    q = select(CandidateRow).where(
        CandidateRow.org_id == _org(org_id), CandidateRow.scan_id == scan_id
    )
    if status is not None:
        q = q.where(CandidateRow.status == status)
    # Tie-break in Python (codepoint order) so ranks don't depend on the DB collation
    # and the web client can reproduce them after a rescore.
    rows = db.scalars(q).all()
    return sorted(rows, key=lambda r: (-r.score, r.title, str(r.id)))


def get_candidate(org_id: uuid.UUID, db: Session, candidate_id: uuid.UUID) -> CandidateRow | None:
    return db.scalar(
        select(CandidateRow).where(CandidateRow.org_id == _org(org_id), CandidateRow.id == candidate_id)
    )


# --- Uploads --------------------------------------------------------------


def save_upload(org_id: uuid.UUID, db: Session, scan_id: uuid.UUID, filename: str, content: bytes) -> ScanUpload:
    up = ScanUpload(org_id=_org(org_id), scan_id=scan_id, filename=filename, size=len(content), content=content)
    db.add(up)
    db.flush()
    return up


def get_upload(org_id: uuid.UUID, db: Session, scan_id: uuid.UUID) -> ScanUpload | None:
    return db.scalar(
        select(ScanUpload).where(ScanUpload.org_id == _org(org_id), ScanUpload.scan_id == scan_id)
    )


def delete_upload(org_id: uuid.UUID, db: Session, scan_id: uuid.UUID) -> None:
    db.execute(delete(ScanUpload).where(ScanUpload.org_id == _org(org_id), ScanUpload.scan_id == scan_id))


# --- Suppressions ---------------------------------------------------------


def suppression_fingerprint(kind: str, text: str, location: str) -> str:
    norm = " ".join(text.lower().split())
    return hashlib.sha256(f"{kind}\0{norm}\0{location.strip()}".encode()).hexdigest()


def list_suppressions(org_id: uuid.UUID, db: Session) -> Sequence[SuppressionRow]:
    return db.scalars(
        select(SuppressionRow)
        .where(SuppressionRow.org_id == _org(org_id))
        .order_by(SuppressionRow.created_at.desc())
    ).all()


def get_suppression(org_id: uuid.UUID, db: Session, suppression_id: uuid.UUID) -> SuppressionRow | None:
    return db.scalar(
        select(SuppressionRow).where(
            SuppressionRow.org_id == _org(org_id), SuppressionRow.id == suppression_id
        )
    )


def add_suppressions(
    org_id: uuid.UUID, db: Session, entries: Iterable[dict]
) -> tuple[list[SuppressionRow], int]:
    """Insert suppressions, skipping ones the org already has.

    Returns the rows (new or pre-existing) and how many were new. Keyed on a
    content fingerprint, so re-importing the same README is a no-op.
    """
    org_id = _org(org_id)
    out: list[SuppressionRow] = []
    created = 0
    seen: dict[str, SuppressionRow] = {}
    for e in entries:
        fp = suppression_fingerprint(e["kind"], e["text"], e.get("location", ""))
        if fp in seen:
            continue
        row = db.scalar(
            select(SuppressionRow).where(SuppressionRow.org_id == org_id, SuppressionRow.fingerprint == fp)
        )
        if row is None:
            row = SuppressionRow(
                org_id=org_id,
                kind=e["kind"],
                text=e["text"],
                location=e.get("location", ""),
                keywords=list(e.get("keywords", [])),
                source=e.get("source", ""),
                fingerprint=fp,
            )
            db.add(row)
            created += 1
        seen[fp] = row
        out.append(row)
    db.flush()
    return out, created


def delete_suppression(org_id: uuid.UUID, db: Session, suppression_id: uuid.UUID) -> bool:
    res = db.execute(
        delete(SuppressionRow).where(
            SuppressionRow.org_id == _org(org_id), SuppressionRow.id == suppression_id
        )
    )
    return (res.rowcount or 0) > 0


# --- Usage ----------------------------------------------------------------


def record_usage(
    org_id: uuid.UUID, db: Session, kind: str, quantity: int, scan_id: uuid.UUID | None = None
) -> UsageEvent:
    ev = UsageEvent(org_id=_org(org_id), kind=kind, quantity=quantity, scan_id=scan_id)
    db.add(ev)
    db.flush()
    return ev


def delete_usage_for_scan(org_id: uuid.UUID, db: Session, scan_id: uuid.UUID, kind: str) -> None:
    db.execute(
        delete(UsageEvent).where(
            UsageEvent.org_id == _org(org_id),
            UsageEvent.scan_id == scan_id,
            UsageEvent.kind == kind,
            UsageEvent.reported_at.is_(None),
        )
    )


def usage_totals(org_id: uuid.UUID, db: Session, since: datetime) -> dict[str, int]:
    rows = db.execute(
        select(UsageEvent.kind, func.coalesce(func.sum(UsageEvent.quantity), 0))
        .where(UsageEvent.org_id == _org(org_id), UsageEvent.created_at >= since)
        .group_by(UsageEvent.kind)
    ).all()
    return {kind: int(total) for kind, total in rows}


def unreported_usage(org_id: uuid.UUID, db: Session, kind: str) -> Sequence[UsageEvent]:
    return db.scalars(
        select(UsageEvent).where(
            UsageEvent.org_id == _org(org_id), UsageEvent.kind == kind, UsageEvent.reported_at.is_(None)
        )
    ).all()


# --- API keys -------------------------------------------------------------


def hash_api_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def create_api_key(org_id: uuid.UUID, db: Session, name: str) -> tuple[ApiKey, str]:
    """Mint a key. The plaintext is returned once and never stored."""
    plaintext = API_KEY_PREFIX + secrets.token_urlsafe(32)
    row = ApiKey(
        org_id=_org(org_id),
        name=name,
        prefix=plaintext[: len(API_KEY_PREFIX) + 6],
        hashed_key=hash_api_key(plaintext),
    )
    db.add(row)
    db.flush()
    return row, plaintext


def list_api_keys(org_id: uuid.UUID, db: Session) -> Sequence[ApiKey]:
    return db.scalars(
        select(ApiKey)
        .where(ApiKey.org_id == _org(org_id), ApiKey.revoked_at.is_(None))
        .order_by(ApiKey.created_at.desc())
    ).all()


def revoke_api_key(org_id: uuid.UUID, db: Session, key_id: uuid.UUID) -> bool:
    row = db.scalar(
        select(ApiKey).where(ApiKey.org_id == _org(org_id), ApiKey.id == key_id, ApiKey.revoked_at.is_(None))
    )
    if row is None:
        return False
    row.revoked_at = utcnow()
    db.flush()
    return True


# --- GitHub installations ---------------------------------------------------


def list_installations(org_id: uuid.UUID, db: Session) -> Sequence[GithubInstallation]:
    return db.scalars(
        select(GithubInstallation).where(
            GithubInstallation.org_id == _org(org_id), GithubInstallation.deleted.is_(False)
        )
    ).all()


def get_installation_for_owner(org_id: uuid.UUID, db: Session, owner: str) -> GithubInstallation | None:
    return db.scalar(
        select(GithubInstallation).where(
            GithubInstallation.org_id == _org(org_id),
            func.lower(GithubInstallation.account_login) == owner.lower(),
            GithubInstallation.deleted.is_(False),
            GithubInstallation.suspended.is_(False),
        )
    )
