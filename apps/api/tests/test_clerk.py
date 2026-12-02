"""Clerk session-token verification and org resolution. Real RS256 + JWKS path."""

from __future__ import annotations

import time

import jwt
import pytest

from .keys import rsa_pair

ISSUER = "https://clerk.example.test"


@pytest.fixture
def clerk(settings_env, monkeypatch):
    key, _ = rsa_pair()
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    jwk.update(kid="ins_test", use="sig", alg="RS256")
    monkeypatch.setenv("CLERK_ISSUER", ISSUER)
    monkeypatch.setenv("CLERK_AUTHORIZED_PARTIES", "http://localhost:3000")
    from ct_api import clerk as clerk_mod
    from ct_api.settings import get_settings

    get_settings.cache_clear()
    clerk_mod._jwks_client.cache_clear()
    fetched = []

    def fake_fetch(self):
        fetched.append(self.uri)
        return {"keys": [jwk]}

    # Only the HTTP fetch is replaced; PyJWKClient still parses the JWKS and
    # selects the key by kid.
    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", fake_fetch)

    def mint(sub="user_1", *, signer=key, kid="ins_test", **overrides):
        now = int(time.time())
        claims = {"iss": ISSUER, "sub": sub, "sid": "sess_1", "azp": "http://localhost:3000",
                  "iat": now, "nbf": now, "exp": now + 60, "v": 2}
        claims.update(overrides)
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(claims, signer, algorithm="RS256", headers={"kid": kid})

    mint.fetched = fetched
    return mint


def _me(client, token, *, cookie=False):
    if cookie:
        client.cookies.set("__session", token)
        try:
            return client.get("/v1/me")
        finally:
            client.cookies.clear()
    return client.get("/v1/me", headers={"Authorization": f"Bearer {token}"})


def test_valid_token_provisions_personal_org(clerk, client):
    r = _me(client, clerk())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["via"] == "clerk" and body["org"]["plan"] == "free"
    assert _me(client, clerk()).json()["org"]["id"] == body["org"]["id"]
    assert clerk.fetched == [ISSUER + "/.well-known/jwks.json"]


def test_session_cookie_accepted(clerk, client):
    assert _me(client, clerk(), cookie=True).status_code == 200


def test_v2_and_v1_org_claims_map_to_same_org(clerk, client):
    a = _me(client, clerk("user_a", o={"id": "org_42", "rol": "admin", "slg": "acme"})).json()
    b = _me(client, clerk("user_b", org_id="org_42", org_role="org:member", org_slug="acme")).json()
    assert a["org"]["id"] == b["org"]["id"]
    assert a["user_id"] != b["user_id"]
    personal = _me(client, clerk("user_a")).json()
    assert personal["org"]["id"] != a["org"]["id"]


@pytest.mark.parametrize(
    "case",
    ["expired", "wrong_issuer", "wrong_key", "unknown_kid", "bad_azp", "no_sub", "pending", "garbage", "hs256", "none"],
)
def test_bad_tokens_fail_closed(clerk, client, case):
    other, _ = rsa_pair()
    now = int(time.time())
    token = {
        "expired": lambda: clerk(exp=now - 60, iat=now - 120, nbf=now - 120),
        "wrong_issuer": lambda: clerk(iss="https://evil.example"),
        "wrong_key": lambda: clerk(signer=other),
        "unknown_kid": lambda: clerk(kid="ins_other"),
        "bad_azp": lambda: clerk(azp="https://evil.example"),
        "no_sub": lambda: clerk(sub=None),
        "pending": lambda: clerk(sts="pending"),
        "garbage": lambda: "not.a.jwt",
        "hs256": lambda: jwt.encode({"iss": ISSUER, "sub": "u", "iat": now, "exp": now + 60}, "k" * 32,
                                    algorithm="HS256", headers={"kid": "ins_test"}),
        "none": lambda: jwt.encode({"iss": ISSUER, "sub": "u", "iat": now, "exp": now + 60}, None,
                                   algorithm="none", headers={"kid": "ins_test"}),
    }[case]()
    r = _me(client, token)
    assert r.status_code == 401, (case, r.text)


def test_unconfigured_clerk_rejects_everything(settings_env, client):
    assert _me(client, "eyJhbGciOiJSUzI1NiJ9.e30.x").status_code == 401


def test_jwks_outage_fails_closed(clerk, client, monkeypatch):
    def boom(self):
        raise jwt.PyJWKClientConnectionError("down")

    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", boom)
    assert _me(client, clerk()).status_code == 401


def test_clerk_orgs_are_isolated(clerk, client, upload_scan):
    a = clerk("user_a", o={"id": "org_a", "rol": "admin", "slg": "a"})
    b = clerk("user_b", o={"id": "org_b", "rol": "admin", "slg": "b"})
    _me(client, a)
    scan = upload_scan(a)
    hb = {"Authorization": f"Bearer {b}"}
    assert client.get(f"/v1/scans/{scan['id']}", headers=hb).status_code == 404
    assert client.get("/v1/scans", headers=hb).json() == []
