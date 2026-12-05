"""Stripe: real SDK requests over a fake transport, real webhook signatures."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
import uuid
from urllib.parse import parse_qs, urlparse

import pytest
import stripe

from ct_api import stripe_billing
from ct_api.models import Org
from ct_api.settings import get_settings

# A locally generated signing secret in the format `stripe listen` prints.
WHSEC = "whsec_" + secrets.token_hex(24)


def sign(payload: bytes, secret: str = WHSEC, t: int | None = None) -> str:
    t = int(time.time()) if t is None else t
    mac = hmac.new(secret.encode(), f"{t}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={t},v1={mac}"


class FakeStripe(stripe.HTTPClient):
    name = "fake"

    def __init__(self):
        super().__init__()
        self.calls: list[tuple[str, str, dict, dict]] = []

    def request(self, method, url, headers, post_data=None, *, _usage=None):
        path = urlparse(url).path
        form = parse_qs(post_data.decode() if isinstance(post_data, bytes) else (post_data or ""))
        self.calls.append((method, path, form, dict(headers or {})))
        bodies = {
            "/v1/customers": {"id": "cus_test_1", "object": "customer"},
            "/v1/checkout/sessions": {"id": "cs_test_1", "object": "checkout.session", "url": "https://checkout.stripe.com/c/pay/cs_test_1"},
            "/v1/billing_portal/sessions": {"id": "bps_1", "object": "billing_portal.session", "url": "https://billing.stripe.com/p/session/1"},
            "/v1/billing/meter_events": {"object": "billing.meter_event", "event_name": "llm_invariants"},
        }
        if path not in bodies:
            return json.dumps({"error": {"message": "nope", "type": "invalid_request_error"}}), 404, {}
        return json.dumps(bodies[path]), 200, {"request-id": "req_1"}

    def close(self):
        pass


@pytest.fixture
def stripe_env(settings_env, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_local")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WHSEC)
    monkeypatch.setenv("STRIPE_PRICE_PRO", "price_pro")
    monkeypatch.setenv("STRIPE_PRICE_TEAM", "price_team")
    monkeypatch.setenv("STRIPE_PRICE_LLM_METERED", "price_llm")
    get_settings.cache_clear()
    fake = FakeStripe()
    monkeypatch.setattr(stripe_billing, "HTTP_CLIENT", fake)
    yield fake
    get_settings.cache_clear()


def _auth(key):
    return {"Authorization": f"Bearer {key}"}


def _post_event(client, event: dict, secret: str = WHSEC, sig: str | None = None):
    body = json.dumps(event).encode()
    return client.post("/v1/webhooks/stripe", content=body,
                       headers={"Stripe-Signature": sig or sign(body, secret), "Content-Type": "application/json"})


def _sub_event(org_id, kind="customer.subscription.updated", status="active", price="price_pro", evt=None,
               customer="cus_test_1", sub="sub_1"):
    return {
        "id": evt or f"evt_{uuid.uuid4().hex}",
        "type": kind,
        "data": {"object": {
            "id": sub, "object": "subscription", "customer": customer, "status": status,
            "metadata": {"org_id": str(org_id)},
            "items": {"data": [
                {"price": {"id": price}, "current_period_start": 1764547200},
                {"price": {"id": "price_llm"}},
            ]},
        }},
    }


def _org(db, org_id):
    db.expire_all()
    return db.get(Org, org_id)


def test_checkout_creates_customer_and_subscription_session(client, make_org, stripe_env):
    org_id, key = make_org(plan="free")
    r = client.post("/v1/billing/checkout", json={"plan": "pro"}, headers=_auth(key))
    assert r.status_code == 200, r.text
    assert r.json()["url"].startswith("https://checkout.stripe.com/")
    (m1, p1, f1, h1), (m2, p2, f2, h2) = stripe_env.calls
    assert (m1, p1) == ("post", "/v1/customers") and f1["metadata[org_id]"] == [str(org_id)]
    assert h1["Idempotency-Key"] == f"customer-{org_id}"
    assert h2["Authorization"] == "Bearer sk_test_local"
    assert f2["mode"] == ["subscription"] and f2["customer"] == ["cus_test_1"]
    assert f2["line_items[0][price]"] == ["price_pro"] and f2["line_items[1][price]"] == ["price_llm"]
    assert f2["client_reference_id"] == [str(org_id)]
    # The customer is reused on a second checkout.
    client.post("/v1/billing/checkout", json={"plan": "team"}, headers=_auth(key))
    assert [c[1] for c in stripe_env.calls[2:]] == ["/v1/checkout/sessions"]


def test_checkout_rejects_enterprise_and_unconfigured(client, make_org, settings_env):
    _, key = make_org(plan="free")
    assert client.post("/v1/billing/checkout", json={"plan": "enterprise"}, headers=_auth(key)).status_code == 422
    r = client.post("/v1/billing/checkout", json={"plan": "pro"}, headers=_auth(key))
    assert r.status_code == 503 and "set STRIPE_" in r.json()["detail"]["message"]


def test_webhook_rejects_bad_signatures(client, make_org, stripe_env):
    org_id, _ = make_org(plan="free")
    event = _sub_event(org_id)
    assert _post_event(client, event, secret="whsec_" + secrets.token_hex(24)).status_code == 400
    assert _post_event(client, event, sig="t=1,v1=deadbeef").status_code == 400
    body = json.dumps(event).encode()
    stale = sign(body, t=int(time.time()) - 3600)
    assert _post_event(client, event, sig=stale).status_code == 400
    r = client.post("/v1/webhooks/stripe", content=body)
    assert r.status_code == 400


def test_subscription_lifecycle_sets_plan(client, make_org, stripe_env, db):
    org_id, key = make_org(plan="free")
    client.post("/v1/billing/checkout", json={"plan": "pro"}, headers=_auth(key))  # binds cus_test_1
    done = {"id": "evt_done", "type": "checkout.session.completed",
            "data": {"object": {"customer": "cus_test_1", "subscription": "sub_1", "client_reference_id": str(org_id)}}}
    assert _post_event(client, done).json()["outcome"] == "linked"

    r = _post_event(client, _sub_event(org_id, "customer.subscription.created"))
    assert r.status_code == 200 and r.json()["outcome"] == "plan=pro status=active"
    org = _org(db, org_id)
    assert org.plan == "pro" and org.stripe_subscription_id == "sub_1"
    assert org.current_period_start.timestamp() == 1764547200
    assert client.get(f"/v1/orgs/{org_id}/usage", headers=_auth(key)).json()["private_repos"] is True

    _post_event(client, _sub_event(org_id, price="price_team"))
    assert _org(db, org_id).plan == "team"
    _post_event(client, _sub_event(org_id, "customer.subscription.deleted", status="canceled"))
    org = _org(db, org_id)
    assert org.plan == "free" and org.stripe_subscription_id is None


def test_webhook_is_deduplicated_by_event_id(client, make_org, stripe_env, db):
    org_id, key = make_org(plan="free")
    client.post("/v1/billing/checkout", json={"plan": "pro"}, headers=_auth(key))
    event = _sub_event(org_id, evt="evt_once")
    assert _post_event(client, event).json()["outcome"].startswith("plan=pro")
    _post_event(client, _sub_event(org_id, "customer.subscription.deleted", status="canceled"))
    assert _post_event(client, event).json() == {"ok": True, "duplicate": True}
    assert _org(db, org_id).plan == "free"


def test_metadata_cannot_upgrade_an_org_bound_to_another_customer(client, make_org, stripe_env, db):
    victim, key = make_org("Victim", plan="free")
    client.post("/v1/billing/checkout", json={"plan": "pro"}, headers=_auth(key))  # victim owns cus_test_1
    attacker, _ = make_org("Attacker", plan="free")
    # A subscription on someone else's customer that claims the victim's org id in metadata.
    r = _post_event(client, _sub_event(victim, customer="cus_other"))
    assert r.json()["outcome"].startswith("ignored")
    assert _org(db, victim).plan == "free" and _org(db, attacker).plan == "free"


def test_meter_event_is_idempotent_per_scan(stripe_env, db, make_org):
    org_id, _ = make_org(plan="free")
    org = _org(db, org_id)
    scan_id = uuid.uuid4()
    assert stripe_billing.report_llm_usage(org, 12, scan_id) is False  # no customer yet
    org.stripe_customer_id = "cus_test_1"
    assert stripe_billing.report_llm_usage(org, 12, scan_id) is True
    _, path, form, _ = stripe_env.calls[-1]
    assert path == "/v1/billing/meter_events"
    assert form["identifier"] == [f"scan-{scan_id}"]
    assert form["payload[value]"] == ["12"] and form["payload[stripe_customer_id]"] == ["cus_test_1"]


def test_meter_event_failure_never_raises(stripe_env, db, make_org, monkeypatch):
    org_id, _ = make_org(plan="free")
    org = _org(db, org_id)
    org.stripe_customer_id = "cus_test_1"
    monkeypatch.setattr(stripe_env, "request", lambda *a, **k: ("{}", 500, {}))
    assert stripe_billing.report_llm_usage(org, 3, uuid.uuid4()) is False
def test_portal_reports_unconfigured_before_missing_customer(client, make_org, settings_env):
    _, key = make_org(plan="pro")
    r = client.post("/v1/billing/portal", headers=_auth(key))
    assert r.status_code == 503 and "set STRIPE_" in r.json()["detail"]["message"]


def test_portal_without_customer_is_409(client, make_org, stripe_env):
    _, key = make_org(plan="pro")
    r = client.post("/v1/billing/portal", headers=_auth(key))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "no_subscription"
    assert stripe_env.calls == []
