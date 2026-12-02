"""Stripe checkout, customer portal and the signed webhook."""

from __future__ import annotations

import logging
from typing import Literal

import stripe
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .. import stripe_billing, system
from ..auth import Principal, require_principal
from ..db import get_db
from ..models import Org
from ..settings import get_settings

log = logging.getLogger("ct_api.billing")
router = APIRouter(prefix="/v1", tags=["billing"])


class CheckoutIn(BaseModel):
    plan: Literal["pro", "team"]


def _unavailable(exc: stripe_billing.BillingNotConfigured) -> HTTPException:
    return HTTPException(503, {"code": "billing_unavailable", "message": f"Stripe is not configured: set {exc}"})


def _stripe_failed(exc: stripe.StripeError) -> HTTPException:
    log.warning("stripe call failed: %s", exc)
    return HTTPException(502, {"code": "stripe_error", "message": exc.user_message or "Stripe request failed"})


@router.post("/billing/checkout")
def checkout(body: CheckoutIn, principal: Principal = Depends(require_principal), db: Session = Depends(get_db)) -> dict:
    s = get_settings()
    org = db.get(Org, principal.org_id)
    try:
        url = stripe_billing.checkout_url(
            db, org, body.plan,
            success_url=f"{s.public_web_url}/settings?billing=success",
            cancel_url=f"{s.public_web_url}/settings?billing=cancelled",
        )
    except stripe_billing.BillingNotConfigured as exc:
        raise _unavailable(exc) from exc
    except stripe.StripeError as exc:
        raise _stripe_failed(exc) from exc
    db.commit()
    return {"url": url}


@router.post("/billing/portal")
def portal(principal: Principal = Depends(require_principal), db: Session = Depends(get_db)) -> dict:
    s = get_settings()
    org = db.get(Org, principal.org_id)
    try:
        url = stripe_billing.portal_url(db, org, return_url=f"{s.public_web_url}/settings")
    except ValueError as exc:
        raise HTTPException(409, {"code": "no_subscription", "message": str(exc)}) from exc
    except stripe_billing.BillingNotConfigured as exc:
        raise _unavailable(exc) from exc
    except stripe.StripeError as exc:
        raise _stripe_failed(exc) from exc
    return {"url": url}


@router.post("/webhooks/stripe")
async def stripe_webhook(
    request: Request,
    stripe_signature: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict:
    payload = await request.body()
    try:
        event = stripe_billing.verify_event(payload, stripe_signature)
    except stripe_billing.BillingNotConfigured as exc:
        raise _unavailable(exc) from exc
    except (stripe.SignatureVerificationError, ValueError) as exc:
        raise HTTPException(400, {"code": "bad_signature", "message": "invalid Stripe-Signature"}) from exc
    if not system.record_delivery(db, "stripe", event.get("id", ""), event.get("type", "")):
        return {"ok": True, "duplicate": True}
    outcome = stripe_billing.apply_event(db, event)
    db.commit()
    log.info("stripe %s %s: %s", event.get("type"), event.get("id"), outcome)
    return {"ok": True, "outcome": outcome}
