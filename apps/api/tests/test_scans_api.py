from __future__ import annotations

import uuid

from conftest import VAULT_SOL


def auth(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}


def test_health(client):
    assert client.get("/healthz").json()["ok"] is True


def test_requires_auth(client):
    assert client.get("/v1/scans").status_code == 401
    assert client.get("/v1/scans", headers=auth("ct_live_nope")).status_code == 401
    assert client.get("/v1/scans", headers=auth("not-a-jwt")).status_code == 401


def test_upload_scan_end_to_end(client, make_org, upload_scan):
    _, key = make_org()
    accepted = upload_scan(key)
    assert accepted["status_url"] == f"/v1/scans/{accepted['id']}"

    scan = client.get(accepted["status_url"], headers=auth(key)).json()
    assert scan["status"] == "complete", scan
    assert scan["invariant_count"] > 0 and scan["candidate_count"] > 0

    md = client.get(f"/v1/scans/{scan['id']}/report", headers=auth(key))
    assert md.status_code == 200
    assert md.headers["content-type"].startswith("text/markdown")
    assert md.text.startswith("# Triage report: project.tar.gz")
    assert "| Why |" in md.text

    js = client.get(f"/v1/scans/{scan['id']}/report.json", headers=auth(key)).json()
    assert js["summary"]["candidates"] == scan["candidate_count"]


def test_post_returns_202_with_location(client, make_org):
    from conftest import make_tarball

    _, key = make_org()
    r = client.post(
        "/v1/scans",
        headers=auth(key),
        files={"file": ("p.tar.gz", make_tarball({"A.sol": VAULT_SOL}), "application/gzip")},
    )
    assert r.status_code == 202
    assert r.headers["location"] == r.json()["status_url"]


def test_candidates_persist_full_breakdown(client, make_org, upload_scan):
    _, key = make_org()
    sid = upload_scan(key)["id"]
    cands = client.get(f"/v1/scans/{sid}/candidates", headers=auth(key)).json()
    assert cands
    top = cands[0]
    assert top["rank"] == 1
    assert top["score_breakdown"], "breakdown must be stored, not just the total"
    assert round(sum(t["points"] for t in top["score_breakdown"]), 1) == top["score"]
    if top["invariant"]:
        assert top["invariant"]["excerpt"]
    scores = [c["score"] for c in cands]
    assert scores == sorted(scores, reverse=True)


def test_report_uses_stored_breakdown(client, db, make_org, upload_scan):
    """Old reports must not change when the scoring model does."""
    from ct_api.models import CandidateRow

    _, key = make_org()
    sid = upload_scan(key)["id"]
    row = db.query(CandidateRow).filter_by(scan_id=uuid.UUID(sid)).order_by(CandidateRow.score.desc()).first()
    row.score = 99.0
    row.score_breakdown = [{"reason": "historical model", "points": 99.0}]
    db.commit()
    md = client.get(f"/v1/scans/{sid}/report", headers=auth(key)).text
    assert "99.0" in md and "historical model" in md


def test_idempotency_key_replays(client, make_org, upload_scan, queue):
    _, key = make_org()
    a = upload_scan(key, idem="k1")
    b = upload_scan(key, idem="k1")
    assert a["id"] == b["id"]
    assert len(queue.enqueued) == 1


def test_idempotency_key_conflict(client, make_org, upload_scan):
    from conftest import make_tarball

    _, key = make_org()
    upload_scan(key, idem="k2")
    r = client.post(
        "/v1/scans",
        headers={**auth(key), "Idempotency-Key": "k2"},
        files={"file": ("p.tar.gz", make_tarball({"Other.sol": "contract X {}"}), "application/gzip")},
    )
    assert r.status_code == 422


def test_idempotency_keys_are_per_org(client, make_org, upload_scan):
    _, k1 = make_org("One")
    _, k2 = make_org("Two")
    a = upload_scan(k1, idem="same")
    b = upload_scan(k2, idem="same")
    assert a["id"] != b["id"]


def test_queue_down_then_retry_with_same_key(client, make_org, queue):
    from conftest import make_tarball

    _, key = make_org()
    files = {"file": ("p.tar.gz", make_tarball({"A.sol": VAULT_SOL}), "application/gzip")}
    queue.fail = True
    r = client.post("/v1/scans", headers={**auth(key), "Idempotency-Key": "q"}, files=files)
    assert r.status_code == 503
    queue.fail = False
    r = client.post("/v1/scans", headers={**auth(key), "Idempotency-Key": "q"}, files=files)
    assert r.status_code == 202
    assert client.get(r.json()["status_url"], headers=auth(key)).json()["status"] == "complete"


def test_report_409_until_complete(client, make_org, upload_scan, queue):
    _, key = make_org()
    queue.run = False
    sid = upload_scan(key)["id"]
    r = client.get(f"/v1/scans/{sid}/report", headers=auth(key))
    assert r.status_code == 409
    assert r.json()["detail"]["status"] == "queued"


def test_repo_url_validation(client, make_org):
    _, key = make_org()
    for bad in ("https://gitlab.com/a/b", "file:///etc", "a/b/c/d", "https://github.com/a/b;rm"):
        r = client.post("/v1/scans", headers=auth(key), json={"repo_url": bad})
        assert r.status_code == 422, bad
    r = client.post("/v1/scans", headers=auth(key), json={"repo_url": "a/b", "ref": "--upload-pack=x"})
    assert r.status_code == 422


def test_patch_candidate_status_rescores(client, make_org, upload_scan):
    _, key = make_org()
    sid = upload_scan(key)["id"]
    cand = client.get(f"/v1/scans/{sid}/candidates", headers=auth(key)).json()[-1]
    r = client.patch(f"/v1/candidates/{cand['id']}", headers=auth(key), json={"status": "confirmed", "notes": "real"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "confirmed" and out["notes"] == "real"
    assert out["score"] > cand["score"]
    assert any("confirmed" in t["reason"] for t in out["score_breakdown"])


def test_poc_scaffold(client, make_org, upload_scan):
    _, key = make_org()
    sid = upload_scan(key)["id"]
    cand = client.get(f"/v1/scans/{sid}/candidates", headers=auth(key)).json()[0]
    r = client.post(f"/v1/scans/{sid}/poc", headers=auth(key), json={"candidate_id": cand["id"]})
    assert r.status_code == 200, r.text
    assert r.json()["filename"].endswith(".t.sol")
    assert "function test" in r.json()["content"]
    rescored = r.json()["candidate"]
    assert rescored["id"] == cand["id"] and rescored["score"] > cand["score"]
    assert any("PoC" in p["reason"] or "poc" in p["reason"].lower() for p in rescored["score_breakdown"])
