"""M5: what an org marks known is suppressed in its later scans, and only its own."""

from __future__ import annotations


def _auth(key):
    return {"Authorization": f"Bearer {key}"}


def _scan(client, upload_scan, key) -> dict:
    sid = upload_scan(key)["id"]
    scan = client.get(f"/v1/scans/{sid}", headers=_auth(key)).json()
    assert scan["status"] == "complete", scan
    return scan


def _top(client, key, scan_id) -> dict:
    cands = client.get(f"/v1/scans/{scan_id}/candidates", headers=_auth(key)).json()
    assert cands
    return cands[0]


def test_marking_known_suppresses_future_scans_in_that_org_only(client, make_org, upload_scan):
    a_id, a = make_org("A")
    _, b = make_org("B")
    first = _scan(client, upload_scan, a)
    top = _top(client, a, first["id"])

    r = client.patch(f"/v1/candidates/{top['id']}", json={"status": "known"}, headers=_auth(a))
    assert r.status_code == 200 and r.json()["status"] == "known"
    sups = client.get("/v1/suppressions", headers=_auth(a)).json()
    assert len(sups) == 1 and sups[0]["source"] == f"candidate:{top['id']}"
    assert sups[0]["location"] == top["location"]

    # Marking it known twice does not duplicate the suppression.
    client.patch(f"/v1/candidates/{top['id']}", json={"status": "known"}, headers=_auth(a))
    assert len(client.get("/v1/suppressions", headers=_auth(a)).json()) == 1

    again = _scan(client, upload_scan, a)
    assert again["actionable_count"] < first["actionable_count"]
    later = {c["location"]: c for c in client.get(f"/v1/scans/{again['id']}/candidates", headers=_auth(a)).json()}
    assert top["location"] not in later or later[top["location"]]["status"] == "known"

    # Org B scanning the identical code sees nothing of A's corpus.
    other = _scan(client, upload_scan, b)
    assert other["actionable_count"] == first["actionable_count"]
    assert client.get("/v1/suppressions", headers=_auth(b)).json() == []


def test_other_org_cannot_touch_suppressions_or_marks(client, make_org, upload_scan):
    _, a = make_org("A")
    _, b = make_org("B")
    scan = _scan(client, upload_scan, a)
    top = _top(client, a, scan["id"])
    created = client.post("/v1/suppressions", json={"kind": "known_issue", "text": "owner can sweep the vault"},
                          headers=_auth(a)).json()

    assert client.delete(f"/v1/suppressions/{created['id']}", headers=_auth(b)).status_code == 404
    assert client.patch(f"/v1/candidates/{top['id']}", json={"status": "known"}, headers=_auth(b)).status_code == 404
    assert client.get(f"/v1/candidates/{top['id']}", headers=_auth(b)).status_code == 404
    assert len(client.get("/v1/suppressions", headers=_auth(a)).json()) == 1
    assert client.get("/v1/suppressions", headers=_auth(b)).json() == []


def test_deleting_a_suppression_restores_the_candidate(client, make_org, upload_scan):
    _, a = make_org("A")
    first = _scan(client, upload_scan, a)
    top = _top(client, a, first["id"])
    client.patch(f"/v1/candidates/{top['id']}", json={"status": "known"}, headers=_auth(a))
    sup = client.get("/v1/suppressions", headers=_auth(a)).json()[0]
    assert client.delete(f"/v1/suppressions/{sup['id']}", headers=_auth(a)).status_code == 204
    assert _scan(client, upload_scan, a)["actionable_count"] == first["actionable_count"]
