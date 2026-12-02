"""Unscoped lookups, kept in one place so they are easy to audit.

Each function here either resolves *which* org a request belongs to (an API
key, a webhook) or is called by the trusted worker with an id it was handed by
the queue. Nothing here is reachable with a user-supplied org id.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from .dal import hash_api_key
from .models import ApiKey, GithubInstallation, Org, Scan, WebhookDelivery, utcnow


def resolve_api_key(db: Session, plaintext: str) -> ApiKey | None:
    row = db.scalar(
        select(ApiKey).where(ApiKey.hashed_key == hash_api_key(plaintext), ApiKey.revoked_at.is_(None))
    )
    if row is not None:
        row.last_used_at = utcnow()
    return row


def load_scan_for_worker(db: Session, scan_id: uuid.UUID) -> Scan | None:
    return db.get(Scan, scan_id)


def org_by_clerk_id(db: Session, clerk_org_id: str) -> Org | None:
    return db.scalar(select(Org).where(Org.clerk_org_id == clerk_org_id))


def org_by_stripe_customer(db: Session, customer_id: str) -> Org | None:
    return db.scalar(select(Org).where(Org.stripe_customer_id == customer_id))


def installation_by_github_id(db: Session, installation_id: int) -> GithubInstallation | None:
    return db.scalar(
        select(GithubInstallation).where(GithubInstallation.installation_id == installation_id)
    )


def record_delivery(db: Session, provider: str, delivery_id: str, event: str) -> bool:
    """Record a webhook delivery. False if it was already processed."""
    exists = db.scalar(
        select(WebhookDelivery).where(
            WebhookDelivery.provider == provider, WebhookDelivery.delivery_id == delivery_id
        )
    )
    if exists is not None:
        return False
    db.add(WebhookDelivery(provider=provider, delivery_id=delivery_id, event=event))
    db.flush()
    return True


def stale_running_scans(db: Session, older_than) -> list[Scan]:
    return list(
        db.scalars(select(Scan).where(Scan.status == "running", Scan.started_at < older_than)).all()
    )
