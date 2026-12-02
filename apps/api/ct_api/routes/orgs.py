"""/v1/orgs, /v1/me and /v1/api-keys."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import dal
from ..auth import Principal, require_principal
from ..billing import period_start
from ..db import get_db
from ..models import Membership
from ..plans import get_plan
from ..schemas import ApiKeyCreate, ApiKeyCreated, ApiKeyOut, UsageOut

router = APIRouter(prefix="/v1", tags=["orgs"])


@router.get("/me")
def me(principal: Principal = Depends(require_principal), db: Session = Depends(get_db)) -> dict:
    org = dal.get_org(principal.org_id, db)
    plan = get_plan(org.plan)
    return {
        "org": {"id": str(org.id), "name": org.name, "slug": org.slug, "plan": plan.id},
        "via": principal.via,
        "user_id": str(principal.user_id) if principal.user_id else None,
    }


@router.get("/orgs/{org_id}/usage", response_model=UsageOut)
def usage(org_id: uuid.UUID, principal: Principal = Depends(require_principal), db: Session = Depends(get_db)):
    # A caller can only see its own org; anything else is indistinguishable
    # from an org that does not exist.
    if org_id != principal.org_id:
        raise HTTPException(404, "org not found")
    org = dal.get_org(principal.org_id, db)
    plan = get_plan(org.plan)
    since = period_start(org)
    totals = dal.usage_totals(principal.org_id, db, since)
    seats = db.scalar(select(func.count(Membership.id)).where(Membership.org_id == principal.org_id)) or 0
    return UsageOut(
        org_id=org.id,
        plan=plan.id,
        period_start=since,
        scans_this_period=dal.count_scans_since(principal.org_id, db, since),
        scan_limit=plan.scans_per_month,
        llm_invariants_this_period=totals.get("llm_invariants", 0),
        llm_invariants_per_scan=plan.llm_invariants_per_scan,
        seats_used=max(seats, 1),
        seat_limit=plan.seats,
        private_repos=plan.private_repos,
    )


@router.get("/api-keys", response_model=list[ApiKeyOut])
def list_keys(principal: Principal = Depends(require_principal), db: Session = Depends(get_db)):
    return dal.list_api_keys(principal.org_id, db)


@router.post("/api-keys", response_model=ApiKeyCreated, status_code=201)
def create_key(body: ApiKeyCreate, principal: Principal = Depends(require_principal), db: Session = Depends(get_db)):
    row, plaintext = dal.create_api_key(principal.org_id, db, body.name)
    db.commit()
    return ApiKeyCreated(
        id=row.id, name=row.name, prefix=row.prefix, last_used_at=row.last_used_at,
        created_at=row.created_at, key=plaintext,
    )


@router.delete("/api-keys/{key_id}", status_code=204)
def delete_key(key_id: uuid.UUID, principal: Principal = Depends(require_principal), db: Session = Depends(get_db)):
    if not dal.revoke_api_key(principal.org_id, db, key_id):
        raise HTTPException(404, "api key not found")
    db.commit()
    return Response(status_code=204)
