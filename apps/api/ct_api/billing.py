"""Plan enforcement: the paywall. Stripe integration lives in ``stripe_billing``."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy.orm import Session

from . import dal
from .models import Org
from .plans import Plan, get_plan


def period_start(org: Org, now: datetime | None = None) -> datetime:
    """The start of the org's current billing period.

    Paid orgs use the Stripe subscription period; everyone else uses the
    calendar month.
    """
    now = now or datetime.now(timezone.utc)
    if org.current_period_start is not None:
        start = org.current_period_start
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        return start
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _paywall(message: str, plan: Plan) -> HTTPException:
    return HTTPException(
        status_code=402,
        detail={"code": "plan_required", "message": message, "plan": plan.id, "upgrade_url": "/settings"},
    )


def enforce_scan_allowed(org: Org, db: Session, *, llm: bool) -> Plan:
    plan = get_plan(org.plan)
    if plan.scans_per_month is not None:
        used = dal.count_scans_since(org.id, db, period_start(org))
        if used >= plan.scans_per_month:
            raise _paywall(
                f"the {plan.name} plan includes {plan.scans_per_month} scans per month; upgrade for unlimited scans",
                plan,
            )
    if llm and plan.llm_invariants_per_scan == 0:
        raise _paywall(f"the LLM pass is not included in the {plan.name} plan", plan)
    return plan


def llm_limit_for(org: Org) -> int | None:
    """How many invariants the model pass may review per scan. 0 means none."""
    return get_plan(org.plan).llm_invariants_per_scan
