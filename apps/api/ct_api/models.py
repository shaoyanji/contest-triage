"""Postgres schema.

Every tenant table carries a non-null ``org_id``. The only rows without one are
global infrastructure: a GitHub installation that has not been claimed by an
org yet, and webhook delivery receipts used for idempotency.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


def _id() -> Mapped[uuid.UUID]:
    return mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


def _org_fk() -> Mapped[uuid.UUID]:
    return mapped_column(Uuid, ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False, index=True)


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class Org(Base):
    __tablename__ = "orgs"

    id: Mapped[uuid.UUID] = _id()
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    clerk_org_id: Mapped[str | None] = mapped_column(String(100), unique=True)
    stripe_customer_id: Mapped[str | None] = mapped_column(String(100), unique=True)
    stripe_subscription_id: Mapped[str | None] = mapped_column(String(100))
    subscription_status: Mapped[str | None] = mapped_column(String(40))
    plan: Mapped[str] = mapped_column(String(40), nullable=False, default="free")
    current_period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = _id()
    org_id: Mapped[uuid.UUID] = _org_fk()
    clerk_user_id: Mapped[str | None] = mapped_column(String(100))
    email: Mapped[str] = mapped_column(String(320), nullable=False, default="")
    name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    role: Mapped[str] = mapped_column(String(40), nullable=False, default="member")
    created_at: Mapped[datetime] = _created()

    __table_args__ = (UniqueConstraint("org_id", "clerk_user_id"),)


class Membership(Base):
    """Users are 1:1 with orgs in v1; the table exists for teams."""

    __tablename__ = "memberships"

    id: Mapped[uuid.UUID] = _id()
    org_id: Mapped[uuid.UUID] = _org_fk()
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    role: Mapped[str] = mapped_column(String(40), nullable=False, default="member")
    created_at: Mapped[datetime] = _created()

    __table_args__ = (UniqueConstraint("org_id", "user_id"),)


class GithubInstallation(Base):
    """A GitHub App installation. ``org_id`` is null until an org claims it."""

    __tablename__ = "github_installations"

    id: Mapped[uuid.UUID] = _id()
    org_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("orgs.id", ondelete="SET NULL"), index=True
    )
    installation_id: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)
    account_login: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    account_type: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    suspended: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = _created()


class Repo(Base):
    __tablename__ = "repos"

    id: Mapped[uuid.UUID] = _id()
    org_id: Mapped[uuid.UUID] = _org_fk()
    provider: Mapped[str] = mapped_column(String(40), nullable=False, default="github")
    full_name: Mapped[str] = mapped_column(String(300), nullable=False)
    default_branch: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    private: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    installation_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = _created()

    __table_args__ = (UniqueConstraint("org_id", "provider", "full_name"),)


class Scan(Base):
    __tablename__ = "scans"

    id: Mapped[uuid.UUID] = _id()
    org_id: Mapped[uuid.UUID] = _org_fk()
    repo_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("repos.id", ondelete="SET NULL"), index=True)
    base_scan_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("scans.id", ondelete="SET NULL"))
    # queued | running | complete | failed
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="queued", index=True)
    # Which parser ran, e.g. "solidity: tree-sitter".
    backend: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    # "git" or "upload"
    source_kind: Mapped[str] = mapped_column(String(20), nullable=False, default="git")
    source_name: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    repo_url: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    ref: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    commit_sha: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    options: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    idempotency_key: Mapped[str | None] = mapped_column(String(200))
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = _created()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(String(60))
    invariant_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    candidate_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    actionable_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    file_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Engine output that is not row-shaped.
    backends: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    suppressions_applied: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    diff: Mapped[dict | None] = mapped_column(JSON)
    diff_markdown: Mapped[str | None] = mapped_column(Text)
    llm: Mapped[dict | None] = mapped_column(JSON)

    __table_args__ = (
        UniqueConstraint("org_id", "idempotency_key", name="uq_scans_org_idempotency"),
        Index("ix_scans_org_created", "org_id", "created_at"),
    )


class ScanUpload(Base):
    """A multipart archive waiting for the worker. Deleted once scanned."""

    __tablename__ = "scan_uploads"

    id: Mapped[uuid.UUID] = _id()
    org_id: Mapped[uuid.UUID] = _org_fk()
    scan_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("scans.id", ondelete="CASCADE"), nullable=False, unique=True)
    filename: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = _created()


class InvariantRow(Base):
    __tablename__ = "invariants"

    id: Mapped[uuid.UUID] = _id()
    org_id: Mapped[uuid.UUID] = _org_fk()
    scan_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("scans.id", ondelete="CASCADE"), nullable=False, index=True)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    file: Mapped[str] = mapped_column(String(500), nullable=False)
    line: Mapped[int] = mapped_column(Integer, nullable=False)
    column: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    function: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    contract: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    expression: Mapped[str] = mapped_column(Text, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    source: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    raw: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # A few lines around the invariant; the clone is gone after the scan.
    excerpt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    excerpt_start_line: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class CandidateRow(Base):
    __tablename__ = "candidates"

    id: Mapped[uuid.UUID] = _id()
    org_id: Mapped[uuid.UUID] = _org_fk()
    scan_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("scans.id", ondelete="CASCADE"), nullable=False, index=True)
    invariant_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("invariants.id", ondelete="SET NULL"))
    title: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    score_breakdown: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.5)
    difficulty: Mapped[float] = mapped_column(Float, nullable=False, default=0.5)
    privileged: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    conditional: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    regression: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    unguarded: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    documented: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    poc_path: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    poc_content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class SuppressionRow(Base):
    """An org's learned known-issue. This is the compounding asset."""

    __tablename__ = "suppressions"

    id: Mapped[uuid.UUID] = _id()
    org_id: Mapped[uuid.UUID] = _org_fk()
    # known_issue | submission
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    location: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    keywords: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    # Free text: "manual", "README.md", "candidate:<id>", ...
    source: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = _created()

    __table_args__ = (UniqueConstraint("org_id", "fingerprint", name="uq_suppressions_org_fingerprint"),)


class UsageEvent(Base):
    __tablename__ = "usage_events"

    id: Mapped[uuid.UUID] = _id()
    org_id: Mapped[uuid.UUID] = _org_fk()
    # scan | llm_invariants
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    scan_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("scans.id", ondelete="SET NULL"))
    reported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()

    __table_args__ = (Index("ix_usage_org_kind_created", "org_id", "kind", "created_at"),)


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[uuid.UUID] = _id()
    org_id: Mapped[uuid.UUID] = _org_fk()
    name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    # The first characters, for display. The key itself is never stored.
    prefix: Mapped[str] = mapped_column(String(20), nullable=False)
    hashed_key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()


class WebhookDelivery(Base):
    """Receipt for a processed webhook, so a retried delivery is a no-op."""

    __tablename__ = "webhook_deliveries"

    id: Mapped[uuid.UUID] = _id()
    provider: Mapped[str] = mapped_column(String(20), nullable=False)
    delivery_id: Mapped[str] = mapped_column(String(200), nullable=False)
    event: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    created_at: Mapped[datetime] = _created()

    __table_args__ = (UniqueConstraint("provider", "delivery_id"),)


TENANT_TABLES = (
    "users",
    "memberships",
    "repos",
    "scans",
    "scan_uploads",
    "invariants",
    "candidates",
    "suppressions",
    "usage_events",
    "api_keys",
)
