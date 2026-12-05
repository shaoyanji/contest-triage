"""GitHub App install flow and webhooks.

TODO: register the App and set GITHUB_APP_ID / GITHUB_APP_PRIVATE_KEY /
GITHUB_WEBHOOK_SECRET (plus GITHUB_APP_SLUG and the App's OAuth client id and
secret). App settings: Setup URL = {PUBLIC_API_URL}/v1/github/callback,
"Request user authorization (OAuth) during installation" on, webhook URL =
{PUBLIC_API_URL}/v1/webhooks/github, permissions Contents: read, Metadata: read.
"""

from __future__ import annotations

import json
import logging
import uuid

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from .. import dal, github_app, system
from ..auth import Principal, require_principal
from ..db import get_db
from ..settings import get_settings

log = logging.getLogger("ct_api.github")
router = APIRouter(prefix="/v1", tags=["github"])


def _http(base_url: str) -> httpx.Client:
    return httpx.Client(base_url=base_url, timeout=15)


@router.get("/github/install")
def install(principal: Principal = Depends(require_principal)) -> dict:
    try:
        return {"url": github_app.install_url(str(principal.org_id))}
    except github_app.NotConfigured as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get("/github/installations")
def installations(principal: Principal = Depends(require_principal), db: Session = Depends(get_db)) -> list[dict]:
    return [
        {
            "installation_id": i.installation_id,
            "account_login": i.account_login,
            "account_type": i.account_type,
            "suspended": i.suspended,
        }
        for i in dal.list_installations(principal.org_id, db)
    ]


@router.get("/github/repos")
def repos(principal: Principal = Depends(require_principal), db: Session = Depends(get_db)) -> list[dict]:
    """Repositories the org's installations can read, for the repo picker."""
    s = get_settings()
    out: list[dict] = []
    for inst in dal.list_installations(principal.org_id, db):
        if inst.suspended:
            continue
        try:
            with _http(s.github_api_url) as client:
                tok = github_app.installation_token(inst.installation_id, client=client).token
                r = client.get(
                    "/installation/repositories",
                    params={"per_page": 100},
                    headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"},
                )
        except github_app.GitHubAppError as exc:
            log.warning("listing repos for installation %s failed: %s", inst.installation_id, exc)
            continue
        if r.status_code == 200:
            out += [
                {"full_name": x["full_name"], "private": x["private"], "default_branch": x.get("default_branch", "")}
                for x in r.json().get("repositories", [])
            ]
    return out


def _user_can_see_installation(code: str, installation_id: int) -> bool:
    """Exchange the OAuth ``code`` and check the user's own installation list."""
    s = get_settings()
    if not (s.github_app_client_id and s.github_app_client_secret):
        raise github_app.NotConfigured("GitHub App OAuth client is not configured")
    with _http(s.github_web_url) as web:
        r = web.post(
            "/login/oauth/access_token",
            data={"client_id": s.github_app_client_id, "client_secret": s.github_app_client_secret, "code": code},
            headers={"Accept": "application/json"},
        )
    user_token = r.json().get("access_token") if r.status_code == 200 else None
    if not user_token:
        return False
    headers = {"Authorization": f"Bearer {user_token}", "Accept": "application/vnd.github+json"}
    with _http(s.github_api_url) as api:
        for page in range(1, 11):
            r = api.get("/user/installations", params={"per_page": 100, "page": page}, headers=headers)
            if r.status_code != 200:
                return False
            batch = r.json().get("installations", [])
            if any(int(i["id"]) == installation_id for i in batch):
                return True
            if len(batch) < 100:
                return False
    return False


@router.get("/github/callback")
def callback(
    installation_id: int,
    state: str = "",
    code: str = "",
    setup_action: str = "install",
    db: Session = Depends(get_db),
):
    """GitHub's post-install redirect. Authenticated by the signed ``state``."""
    s = get_settings()
    org_ref = github_app.verify_state(state)
    if org_ref is None:
        raise HTTPException(400, "invalid or expired install state; start again from settings")
    org_id = uuid.UUID(org_ref)
    settings_url = f"{s.public_web_url.rstrip('/')}/settings"
    if setup_action == "request":
        # An org member asked an owner to approve; nothing is installed yet.
        return RedirectResponse(f"{settings_url}?github=requested", status_code=303)
    if not code:
        raise HTTPException(400, "missing OAuth code; enable user authorization during installation")
    try:
        if not _user_can_see_installation(code, installation_id):
            raise HTTPException(403, "you do not have access to that installation")
        with _http(s.github_api_url) as client:
            inst = github_app.get_installation(installation_id, client=client)
    except github_app.NotConfigured as exc:
        raise HTTPException(503, str(exc)) from exc
    except github_app.GitHubAppError as exc:
        raise HTTPException(502, str(exc)) from exc
    account = inst.get("account") or {}
    try:
        system.claim_installation(
            db, org_id, installation_id,
            account_login=account.get("login", ""), account_type=account.get("type", ""),
        )
    except system.InstallationClaimed:
        db.rollback()
        raise HTTPException(409, "that installation is connected to another organization")
    db.commit()
    return RedirectResponse(f"{settings_url}?github=connected", status_code=303)


@router.post("/webhooks/github")
async def webhook(
    request: Request,
    x_hub_signature_256: str | None = Header(default=None),
    x_github_event: str = Header(default=""),
    x_github_delivery: str = Header(default=""),
    db: Session = Depends(get_db),
) -> dict:
    body = await request.body()
    if not github_app.verify_webhook_signature(body, x_hub_signature_256, get_settings().github_webhook_secret):
        raise HTTPException(401, "invalid signature")
    if not x_github_delivery:
        raise HTTPException(400, "missing X-GitHub-Delivery")
    if not system.record_delivery(db, "github", x_github_delivery, x_github_event):
        return {"ok": True, "duplicate": True}

    payload = json.loads(body or b"{}")
    action = payload.get("action", "")
    inst = payload.get("installation") or {}
    if x_github_event == "installation" and inst.get("id"):
        account = inst.get("account") or {}
        row = system.upsert_installation(
            db, int(inst["id"]), account_login=account.get("login", ""), account_type=account.get("type", "")
        )
        if action == "deleted":
            row.deleted = True
        elif action == "suspend":
            row.suspended = True
        elif action == "unsuspend":
            row.suspended = False
    db.commit()
    log.info("github webhook %s/%s delivery=%s", x_github_event, action, x_github_delivery)
    return {"ok": True}
