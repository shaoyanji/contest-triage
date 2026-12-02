"""Plans and their limits. Prices live in Stripe; this is what they buy."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Plan:
    id: str
    name: str
    price_usd: int | None
    scans_per_month: int | None  # None = unlimited
    private_repos: bool
    llm_invariants_per_scan: int | None  # 0 = no LLM pass, None = uncapped
    seats: int | None


PLANS: dict[str, Plan] = {
    "free": Plan("free", "Free", 0, 3, False, 0, 1),
    "pro": Plan("pro", "Pro", 49, None, True, 100, 1),
    "team": Plan("team", "Team", 199, None, True, 500, 5),
    "enterprise": Plan("enterprise", "Enterprise", None, None, True, None, None),
}


def get_plan(plan_id: str | None) -> Plan:
    return PLANS.get(plan_id or "free", PLANS["free"])
