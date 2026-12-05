"""Cross-org isolation. One missing filter is a leak, so each surface is checked."""

from __future__ import annotations

import uuid

import pytest


def auth(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}


def test_dal_requires_org_id(db):
    from ct_api import dal

    with pytest.raises(dal.OrgRequired):
        dal.list_scans(None, db)
    with pytest.raises(dal.OrgRequired):
        dal.list_scans("not-a-uuid", db)
    with pytest.raises((dal.OrgRequired, AttributeError)):
        dal.get_scan(db, uuid.uuid4(), uuid.uuid4())  # arguments swapped


def test_dal_signatures_take_org_first():
    import inspect

    from ct_api import dal

    for name, fn in inspect.getmembers(dal, inspect.isfunction):
        if fn.__module__ != dal.__name__ or name.startswith("_"):
            continue
        params = list(inspect.signature(fn).parameters)
        if name in {"hash_api_key", "suppression_fingerprint"}:
            continue
        assert params[:2] == ["org_id", "db"], f"dal.{name} must take (org_id, db, ...)"


def test_other_org_cannot_see_scan(client, make_org, upload_scan):
    _, k1 = make_org("One")
    _, k2 = make_org("Two")
    sid = upload_scan(k1)["id"]
    cand = client.get(f"/v1/scans/{sid}/candidates", headers=auth(k1)).json()[0]

    assert client.get("/v1/scans", headers=auth(k2)).json() == []
    for path in (f"/v1/scans/{sid}", f"/v1/scans/{sid}/report", f"/v1/scans/{sid}/report.json",
                 f"/v1/scans/{sid}/candidates", f"/v1/scans/{sid}/diff", f"/v1/candidates/{cand['id']}"):
        assert client.get(path, headers=auth(k2)).status_code == 404, path
    r = client.patch(f"/v1/candidates/{cand['id']}", headers=auth(k2), json={"status": "rejected"})
    assert r.status_code == 404
    r = client.post(f"/v1/scans/{sid}/poc", headers=auth(k2), json={"candidate_id": cand["id"]})
    assert r.status_code == 404


def test_cannot_diff_against_other_orgs_scan(client, make_org, upload_scan):
    _, k1 = make_org("One")
    _, k2 = make_org("Two")
    sid = upload_scan(k1)["id"]
    r = client.post("/v1/scans", headers=auth(k2), json={"repo_url": "a/b", "base_scan_id": sid})
    assert r.status_code == 404


def test_api_keys_scoped(client, make_org):
    o1, k1 = make_org("One")
    _, k2 = make_org("Two")
    keys = client.get("/v1/api-keys", headers=auth(k1)).json()
    assert len(keys) == 1
    assert client.delete(f"/v1/api-keys/{keys[0]['id']}", headers=auth(k2)).status_code == 404
    assert client.get(f"/v1/orgs/{o1}/usage", headers=auth(k2)).status_code == 404


def test_api_key_hashed_at_rest(client, db, make_org):
    from ct_api.models import ApiKey

    _, key = make_org()
    assert key.startswith("ct_live_")
    rows = db.query(ApiKey).all()
    assert all(key not in (r.hashed_key, r.prefix) for r in rows)
    r = client.post("/v1/api-keys", headers=auth(key), json={"name": "ci"})
    assert r.status_code == 201
    new = r.json()["key"]
    assert client.get("/v1/me", headers=auth(new)).status_code == 200
    kid = r.json()["id"]
    assert client.delete(f"/v1/api-keys/{kid}", headers=auth(key)).status_code == 204
    assert client.get("/v1/me", headers=auth(new)).status_code == 401
