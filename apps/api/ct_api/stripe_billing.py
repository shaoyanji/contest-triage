"""Stripe subscriptions and metered LLM usage, built on the real Stripe SDK.

Keys and price ids come from the environment (test-mode in development).
TODO: swap in live keys (STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET and the
STRIPE_PRICE_* ids from live mode).
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone

import stripe
from sqlalchemy.orm import Session

from . import system
from .models import Org
from .settings import Settings, get_settings

log = logging.getLogger("ct_api.stripe")

# Tests inject a transport here; production uses the SDK's default client.
HTTP_CLIENT: stripe.HTTPClient | None = None

ACTIVE = {"active", "trialing", "past_due"}
ENDED = {"canceled", "unpaid", "incomplete_expired"}


class BillingNotConfigured(Exception):
    """A Stripe setting is missing; ``str(exc)`` names it."""


def _settings(settings: Settings | None) -> Settings:
    return settings or get_settings()


def client(settings: Settings | None = None) -> stripe.StripeClient:
    s = _settings(settings)
    if not s.stripe_secret_key:
        raise BillingNotConfigured("STRIPE_SECRET_KEY")
    return stripe.StripeClient(s.stripe_secret_key, http_client=HTTP_CLIENT, max_network_retries=2)


def price_for_plan(plan: str, settings: Settings | None = None) -> str:
    s = _settings(settings)
    price = {"pro": s.stripe_price_pro, "team": s.stripe_price_team}.get(plan)
    if price is None:
        raise ValueError(f"no self-serve checkout for plan {plan!r}")
    if not price:
        raise BillingNotConfigured(f"STRIPE_PRICE_{plan.upper()}")
    return price


def plan_for_price(price_id: str, settings: Settings | None = None) -> str | None:
    s = _settings(settings)
    return {s.stripe_price_pro: "pro", s.stripe_price_team: "team"}.get(price_id) if price_id else None


def ensure_customer(db: Session, org: Org, settings: Settings | None = None) -> str:
    if org.stripe_customer_id:
        return org.stripe_customer_id
    customer = client(settings).v1.customers.create(
        params={"name": org.name, "metadata": {"org_id": str(org.id)}},
        options={"idempotency_key": f"customer-{org.id}"},
    )
    org.stripe_customer_id = customer.id
    db.flush()
    return customer.id


def checkout_url(db: Session, org: Org, plan: str, *, success_url: str, cancel_url: str,
                 settings: Settings | None = None) -> str:
    s = _settings(settings)
    price = price_for_plan(plan, s)
    customer = ensure_customer(db, org, s)
    items: list[dict] = [{"price": price, "quantity": 1}]
    if s.stripe_price_llm_metered:
        items.append({"price": s.stripe_price_llm_metered})
    meta = {"org_id": str(org.id), "plan": plan}
    session = client(s).v1.checkout.sessions.create(
        params={
            "mode": "subscription",
            "customer": customer,
            "client_reference_id": str(org.id),
            "line_items": items,
            "success_url": success_url,
            "cancel_url": cancel_url,
            "metadata": meta,
            "subscription_data": {"metadata": meta},
        }
    )
    return session.url


def portal_url(db: Session, org: Org, *, return_url: str, settings: Settings | None = None) -> str:
    stripe_client = client(settings)
    if not org.stripe_customer_id:
        raise ValueError("org has no Stripe customer yet")
    session = stripe_client.v1.billing_portal.sessions.create(
        params={"customer": org.stripe_customer_id, "return_url": return_url}
    )
    return session.url


def report_llm_usage(org: Org, quantity: int, scan_id: uuid.UUID, settings: Settings | None = None) -> bool:
    """Send a meter event for a scan's LLM invariants. Never raises.

    The identifier is derived from the scan id, so a retried scan is not
    billed twice: Stripe drops meter events with a repeated identifier.
    """
    s = _settings(settings)
    if quantity <= 0 or not org.stripe_customer_id or not s.stripe_secret_key:
        return False
    try:
        client(s).v1.billing.meter_events.create(
            params={
                "event_name": s.stripe_meter_event_name,
                "identifier": f"scan-{scan_id}",
                "payload": {"stripe_customer_id": org.stripe_customer_id, "value": str(quantity)},
            }
        )
    except stripe.StripeError as exc:
        log.warning("meter event for scan %s failed: %s", scan_id, exc)
        return False
    return True


def verify_event(payload: bytes, signature: str | None, settings: Settings | None = None) -> dict:
    """Verify a ``Stripe-Signature`` header and return the event.

    Raises ``stripe.SignatureVerificationError`` on a bad or stale signature.
    """
    s = _settings(settings)
    if not s.stripe_webhook_secret:
        raise BillingNotConfigured("STRIPE_WEBHOOK_SECRET")
    body = payload.decode("utf-8")
    stripe.WebhookSignature.verify_header(body, signature or "", s.stripe_webhook_secret, 300)
    return json.loads(body)


def _ts(value) -> datetime | None:
    return datetime.fromtimestamp(int(value), timezone.utc) if value else None


def _org_for(db: Session, obj: dict) -> Org | None:
    if obj.get("customer"):
        org = system.org_by_stripe_customer(db, obj["customer"])
        if org is not None:
            return org
    raw = obj.get("client_reference_id") or (obj.get("metadata") or {}).get("org_id")
    try:
        org = db.get(Org, uuid.UUID(raw)) if raw else None
    except ValueError:
        return None
    # Only trust metadata for an org that is not already bound to another customer.
    if org is not None and org.stripe_customer_id and obj.get("customer") not in (None, org.stripe_customer_id):
        return None
    return org


def apply_event(db: Session, event: dict, settings: Settings | None = None) -> str:
    """Apply a verified webhook event to the org's plan. Returns what happened."""
    s = _settings(settings)
    kind = event.get("type", "")
    obj = (event.get("data") or {}).get("object") or {}
    org = _org_for(db, obj)
    if org is None:
        return "ignored: no matching org"

    if kind == "checkout.session.completed":
        if obj.get("customer"):
            org.stripe_customer_id = obj["customer"]
        if obj.get("subscription"):
            org.stripe_subscription_id = obj["subscription"]
        return "linked"

    if kind in ("customer.subscription.created", "customer.subscription.updated"):
        items = (obj.get("items") or {}).get("data") or []
        plans = [p for p in (plan_for_price((i.get("price") or {}).get("id", ""), s) for i in items) if p]
        status = obj.get("status", "")
        org.stripe_subscription_id = obj.get("id")
        org.subscription_status = status
        period = obj.get("current_period_start") or next(
            (i.get("current_period_start") for i in items if i.get("current_period_start")), None
        )
        if status in ACTIVE and plans:
            org.plan = "team" if "team" in plans else plans[0]
            org.current_period_start = _ts(period)
        elif status in ENDED:
            org.plan = "free"
            org.current_period_start = None
        return f"plan={org.plan} status={status}"

    if kind == "customer.subscription.deleted":
        if org.stripe_subscription_id not in (None, obj.get("id")):
            return "ignored: not the current subscription"
        org.plan = "free"
        org.subscription_status = "canceled"
        org.stripe_subscription_id = None
        org.current_period_start = None
        return "plan=free status=canceled"

    if kind == "invoice.payment_failed":
        org.subscription_status = "past_due"
        return "status=past_due"

    return f"ignored: {kind}"
