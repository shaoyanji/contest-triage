"""GitHub App crypto, token minting, install callback and webhooks."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone

import httpx
import jwt
import pytest

from .keys import rsa_pair

SECRET = "whsec-local-test"


@pytest.fixture
def app_key(settings_env, monkeypatch):
    key, pem = rsa_pair()
    monkeypatch.setenv("GITHUB_APP_ID", "123456")
    monkeypatch.setenv("GITHUB_APP_SLUG", "contest-triage-test")
    # Single-line env form with literal \n, as most hosts store it.
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY", pem.replace("\n", "\\n"))
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("GITHUB_APP_CLIENT_ID", "Iv1.test")
    monkeypatch.setenv("GITHUB_APP_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("APP_SECRET", "state-secret")
    from ct_api import github_app
    from ct_api.settings import get_settings

    get_settings.cache_clear()
    github_app._cache.clear()
    return key


def _verify_app_jwt(token: str, key) -> dict:
    return jwt.decode(token, key.public_key(), algorithms=["RS256"], options={"require": ["iat", "exp", "iss"]})


def test_app_jwt_is_rs256_signed_and_short_lived(app_key):
    from ct_api.github_app import app_jwt

    now = time.time()
    claims = _verify_app_jwt(app_jwt(now=now), app_key)
    assert claims["iss"] == "123456"
    assert claims["iat"] <= now - 30
    assert claims["exp"] - claims["iat"] <= 600  # GitHub's hard cap


def test_app_jwt_does_not_verify_under_another_key(app_key):
    from ct_api.github_app import app_jwt

    other, _ = rsa_pair()
    with pytest.raises(jwt.InvalidSignatureError):
        _verify_app_jwt(app_jwt(), other)


def test_unconfigured_app_raises(settings_env):
    from ct_api.github_app import NotConfigured, app_jwt

    with pytest.raises(NotConfigured):
        app_jwt()


def _token_server(app_key, calls, expires_in=timedelta(hours=1)):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.url.path == "/app/installations/42/access_tokens"
        bearer = request.headers["authorization"].removeprefix("Bearer ")
        assert _verify_app_jwt(bearer, app_key)["iss"] == "123456"
        assert json.loads(request.content)["permissions"] == {"contents": "read", "metadata": "read"}
        exp = (datetime.now(timezone.utc) + expires_in).strftime("%Y-%m-%dT%H:%M:%SZ")
        return httpx.Response(201, json={"token": f"ghs_{len(calls)}", "expires_at": exp})

    return httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler))


def test_installation_token_minted_with_app_jwt_and_cached(app_key):
    from ct_api.github_app import installation_token

    calls: list = []
    client = _token_server(app_key, calls)
    first = installation_token(42, client=client)
    assert first.token == "ghs_1"
    assert first.expires_at > datetime.now(timezone.utc) + timedelta(minutes=50)
    assert installation_token(42, client=client).token == "ghs_1"
    assert len(calls) == 1


def test_installation_token_reminted_near_expiry(app_key):
    from ct_api.github_app import installation_token

    calls: list = []
    client = _token_server(app_key, calls, expires_in=timedelta(minutes=2))
    installation_token(42, client=client)
    assert installation_token(42, client=client).token == "ghs_2"


def test_installation_token_error_is_raised(app_key):
    from ct_api.github_app import GitHubAppError, installation_token

    client = httpx.Client(base_url="https://api.github.com",
                          transport=httpx.MockTransport(lambda r: httpx.Response(404, json={})))
    with pytest.raises(GitHubAppError):
        installation_token(42, client=client)


def test_state_is_signed_and_expires(app_key):
    from ct_api.github_app import sign_state, verify_state

    state = sign_state("org-1")
    assert verify_state(state) == "org-1"
    payload, mac = state.split(".")
    assert verify_state(f"{payload}.{mac[:-2]}xx") is None
    assert verify_state(state, now=time.time() + 3600) is None
    assert verify_state("garbage") is None


# --- webhooks -------------------------------------------------------------------


def _sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _post_hook(client, event: str, payload: dict, delivery: str, secret: str = SECRET):
    body = json.dumps(payload).encode()
    return client.post(
        "/v1/webhooks/github",
        content=body,
        headers={"X-GitHub-Event": event, "X-GitHub-Delivery": delivery,
                 "X-Hub-Signature-256": _sign(body, secret), "Content-Type": "application/json"},
    )


def _install_payload(action: str, inst_id: int = 42, login: str = "acme") -> dict:
    return {"action": action, "installation": {"id": inst_id, "account": {"login": login, "type": "Organization"}}}


def test_webhook_rejects_bad_or_missing_signature(app_key, client):
    body = json.dumps(_install_payload("created")).encode()
    base = {"X-GitHub-Event": "installation", "X-GitHub-Delivery": "d1"}
    assert client.post("/v1/webhooks/github", content=body, headers=base).status_code == 401
    bad = {**base, "X-Hub-Signature-256": _sign(body, "wrong")}
    assert client.post("/v1/webhooks/github", content=body, headers=bad).status_code == 401
    tampered = {**base, "X-Hub-Signature-256": _sign(body)}
    assert client.post("/v1/webhooks/github", content=body + b" ", headers=tampered).status_code == 401


def test_webhook_fails_closed_without_secret(settings_env, client):
    r = _post_hook(client, "ping", {}, "d0", secret="")
    assert r.status_code == 401


def test_webhook_records_installation_unclaimed_and_dedupes(app_key, client, db):
    from ct_api import system

    assert _post_hook(client, "installation", _install_payload("created"), "d1").json() == {"ok": True}
    row = system.installation_by_github_id(db, 42)
    assert row.account_login == "acme" and row.org_id is None
    r = _post_hook(client, "installation", _install_payload("deleted"), "d1")
    assert r.json()["duplicate"] is True
    db.expire_all()
    assert system.installation_by_github_id(db, 42).deleted is False

    _post_hook(client, "installation", _install_payload("suspend"), "d2")
    db.expire_all()
    assert system.installation_by_github_id(db, 42).suspended is True
    _post_hook(client, "installation", _install_payload("deleted"), "d3")
    db.expire_all()
    assert system.installation_by_github_id(db, 42).deleted is True


# --- install callback ---------------------------------------------------------------


@pytest.fixture
def github_api(app_key, monkeypatch):
    """Fake github.com + api.github.com for the callback's three calls."""
    state = {"user_installations": [42], "account": "acme"}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/login/oauth/access_token":
            ok = b"code=good" in request.content
            return httpx.Response(200, json={"access_token": "ghu_user"} if ok else {"error": "bad_verification_code"})
        if path == "/user/installations":
            assert request.headers["authorization"] == "Bearer ghu_user"
            return httpx.Response(200, json={"installations": [{"id": i} for i in state["user_installations"]]})
        if path.startswith("/app/installations/"):
            _verify_app_jwt(request.headers["authorization"].removeprefix("Bearer "), app_key)
            return httpx.Response(200, json={"id": 42, "account": {"login": state["account"], "type": "Organization"}})
        return httpx.Response(404)

    from ct_api.routes import github as routes

    monkeypatch.setattr(routes, "_http",
                        lambda base: httpx.Client(base_url=base, transport=httpx.MockTransport(handler)))
    return state


def _callback(client, state: str, code: str = "good", inst: int = 42):
    return client.get("/v1/github/callback", params={"installation_id": inst, "state": state, "code": code,
                                                     "setup_action": "install"}, follow_redirects=False)


def test_install_url_carries_signed_state(github_api, client, make_org):
    from ct_api.github_app import verify_state

    org_id, key = make_org()
    url = client.get("/v1/github/install", headers={"Authorization": f"Bearer {key}"}).json()["url"]
    assert url.startswith("https://github.com/apps/contest-triage-test/installations/new?state=")
    assert verify_state(url.split("state=")[1]) == str(org_id)


def test_install_url_503_when_unconfigured(settings_env, client, make_org):
    _, key = make_org()
    assert client.get("/v1/github/install", headers={"Authorization": f"Bearer {key}"}).status_code == 503


def test_callback_claims_installation_for_org(github_api, client, make_org, db):
    from ct_api import dal
    from ct_api.github_app import sign_state

    org_id, key = make_org()
    r = _callback(client, sign_state(str(org_id)))
    assert r.status_code == 303 and r.headers["location"].endswith("/settings?github=connected")
    listed = client.get("/v1/github/installations", headers={"Authorization": f"Bearer {key}"}).json()
    assert listed == [{"installation_id": 42, "account_login": "acme", "account_type": "Organization",
                       "suspended": False}]
    assert dal.get_installation_for_owner(org_id, db, "ACME") is not None


def test_callback_rejects_forged_state(github_api, client, make_org):
    make_org()
    assert _callback(client, "forged.state").status_code == 400


def test_callback_rejects_user_without_access(github_api, client, make_org):
    from ct_api.github_app import sign_state

    org_id, _ = make_org()
    github_api["user_installations"] = [7]  # attacker guesses someone else's id
    assert _callback(client, sign_state(str(org_id))).status_code == 403
    assert _callback(client, sign_state(str(org_id)), code="bad").status_code == 403


def test_installation_cannot_move_between_orgs(github_api, client, make_org, db):
    from ct_api import dal
    from ct_api.github_app import sign_state

    a, _ = make_org("A")
    b, key_b = make_org("B")
    assert _callback(client, sign_state(str(a))).status_code == 303
    assert _callback(client, sign_state(str(b))).status_code == 409
    assert client.get("/v1/github/installations", headers={"Authorization": f"Bearer {key_b}"}).json() == []
    assert dal.get_installation_for_owner(b, db, "acme") is None


def test_worker_uses_installation_token_for_claimed_owner(github_api, client, make_org, db, monkeypatch):
    from ct_api import github_app
    from ct_api.github_app import InstallationToken, sign_state
    from ct_worker import jobs

    org_id, _ = make_org()
    _callback(client, sign_state(str(org_id)))
    minted = []
    monkeypatch.setattr(github_app, "installation_token",
                        lambda iid, **kw: minted.append(iid) or InstallationToken("ghs_x", datetime.now(timezone.utc)))
    assert jobs._token_for(org_id, db, "acme") == "ghs_x"
    assert minted == [42]
    other, _ = make_org("Other")
    assert jobs._token_for(other, db, "acme") == ""


def test_repo_picker_lists_installation_repos(github_api, client, make_org, monkeypatch):
    from ct_api import github_app
    from ct_api.github_app import InstallationToken, sign_state
    from ct_api.routes import github as routes

    org_id, key = make_org()
    _callback(client, sign_state(str(org_id)))
    monkeypatch.setattr(github_app, "installation_token",
                        lambda iid, **kw: InstallationToken("ghs_x", datetime.now(timezone.utc)))

    def handler(request):
        assert request.headers["authorization"] == "Bearer ghs_x"
        return httpx.Response(200, json={"repositories": [{"full_name": "acme/vault", "private": True}]})

    monkeypatch.setattr(routes, "_http", lambda base: httpx.Client(base_url=base, transport=httpx.MockTransport(handler)))
    r = client.get("/v1/github/repos", headers={"Authorization": f"Bearer {key}"})
    assert r.json() == [{"full_name": "acme/vault", "private": True, "default_branch": ""}]
    _, other = make_org("Other")
    assert client.get("/v1/github/repos", headers={"Authorization": f"Bearer {other}"}).json() == []
