from __future__ import annotations

import io
import os
import sys
import tarfile
import time
import uuid
import zipfile
from pathlib import Path

import httpx
import pytest

from conftest import VAULT_SOL, make_tarball

sys.path.insert(0, str(Path(__file__).parent))


def auth(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}


def _counts(db, scan_id):
    from ct_api.models import CandidateRow, InvariantRow, UsageEvent

    sid = uuid.UUID(str(scan_id))
    db.expire_all()
    return (
        db.query(InvariantRow).filter_by(scan_id=sid).count(),
        db.query(CandidateRow).filter_by(scan_id=sid).count(),
        db.query(UsageEvent).filter_by(scan_id=sid, kind="scan").count(),
    )


# --- Idempotent retry -------------------------------------------------------


def _requeue_as_crashed(db, scan_id, upload: bytes | None = None):
    """Put a completed scan back in the state a dead worker would leave it."""
    from ct_api import dal
    from ct_api.models import Scan

    scan = db.get(Scan, uuid.UUID(str(scan_id)))
    scan.status = "running"
    if upload is not None and dal.get_upload(scan.org_id, db, scan.id) is None:
        dal.save_upload(scan.org_id, db, scan.id, "project.tar.gz", upload)
    db.commit()


def test_retry_after_crash_does_not_duplicate(client, db, make_org, upload_scan):
    from ct_worker import jobs

    _, key = make_org()
    sid = upload_scan(key)["id"]
    before = _counts(db, sid)
    assert before[0] > 0 and before[1] > 0 and before[2] == 1

    _requeue_as_crashed(db, sid, make_tarball({"src/Vault.sol": VAULT_SOL}))
    assert jobs.run_scan(sid) == "complete"
    assert _counts(db, sid) == before


def test_completed_scan_is_not_rerun(client, db, make_org, upload_scan):
    from ct_worker import jobs

    _, key = make_org()
    sid = upload_scan(key)["id"]
    assert jobs.run_scan(sid) == "already-complete"


def test_failed_persist_leaves_no_partial_results(client, db, make_org, upload_scan, queue, monkeypatch):
    """A half-written scan that looks complete is worse than a failed one."""
    from ct_api import dal
    from ct_worker import jobs

    _, key = make_org()
    queue.run = False
    sid = upload_scan(key)["id"]

    def boom(*a, **k):
        raise RuntimeError("db went away after candidates were written")

    monkeypatch.setattr(dal, "record_usage", boom)
    assert jobs.run_scan(sid) == "failed"
    assert _counts(db, sid) == (0, 0, 0)
    scan = client.get(f"/v1/scans/{sid}", headers=auth(key)).json()
    assert scan["status"] == "failed" and scan["error_code"] == "engine_error"
    assert client.get(f"/v1/scans/{sid}/report", headers=auth(key)).status_code == 409

    monkeypatch.undo()
    from ct_worker import jobs as j2
    from conftest import run_in_process

    monkeypatch.setattr(j2, "RUNNER", run_in_process)
    _requeue_as_crashed(db, sid)
    assert j2.run_scan(sid) == "complete"
    assert _counts(db, sid)[1] > 0


def test_scratch_dir_is_per_scan_and_removed(client, db, make_org, upload_scan, monkeypatch, tmp_path):
    from ct_worker import jobs

    seen: list[str] = []
    real = jobs.RUNNER

    def spy(job, timeout, mem=0):
        seen.append(job["workdir"])
        assert Path(job["workdir"]).is_dir()
        return real(job, timeout, mem)

    monkeypatch.setattr(jobs, "RUNNER", spy)
    _, key = make_org()
    a = upload_scan(key)["id"]
    b = upload_scan(key, {"src/Vault.sol": VAULT_SOL + "\n// v2\n"})["id"]
    assert len(seen) == 2 and seen[0] != seen[1]
    assert a in seen[0] and b in seen[1]
    assert not any(Path(p).exists() for p in seen)


def test_upload_is_deleted_after_scan(client, db, make_org, upload_scan):
    from ct_api.models import ScanUpload

    _, key = make_org()
    upload_scan(key)
    assert db.query(ScanUpload).count() == 0


def test_unknown_scan_id_is_ignored(db, queue):
    from ct_worker import jobs

    assert jobs.run_scan(str(uuid.uuid4())) == "missing"


# --- Hard timeout ------------------------------------------------------------


def test_timeout_kills_whole_process_group(tmp_path):
    from ct_worker.runner import run_isolated

    import hang_target

    job = {"workdir": str(tmp_path)}
    start = time.monotonic()
    out = run_isolated(job, timeout=2, target=hang_target.hang)
    assert time.monotonic() - start < 20
    assert not out.ok and out.error["code"] == "timeout"
    pid = int((tmp_path / "grandchild.pid").read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail("grandchild survived the timeout")


def test_child_errors_are_structured(tmp_path):
    from ct_worker.runner import run_isolated

    job = {"workdir": str(tmp_path), "source_kind": "upload", "upload_name": "x.tar.gz",
           "limits": {"max_repo_size_mb": 1, "max_repo_files": 10, "clone_timeout_seconds": 5,
                      "max_scan_files_in_scope": 10}}
    (tmp_path / "upload.bin").write_bytes(b"not an archive")
    out = run_isolated(job, timeout=60)
    assert not out.ok and out.error["code"] == "upload_invalid"


# --- Archive safety ------------------------------------------------------------


def _tar(entries) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for info, data in entries:
            tf.addfile(info, io.BytesIO(data) if data is not None else None)
    return buf.getvalue()


def test_tar_path_traversal_refused(tmp_path):
    from ct_api.errors import ScanError
    from ct_worker.fetch import extract_archive

    info = tarfile.TarInfo("../../evil.sol")
    info.size = 3
    with pytest.raises(ScanError) as exc:
        extract_archive(_tar([(info, b"abc")]), "x.tar", tmp_path / "out", max_files=10, max_bytes=1000)
    assert exc.value.code == "upload_invalid"
    assert not (tmp_path.parent / "evil.sol").exists()


def test_tar_symlinks_skipped(tmp_path):
    from ct_worker.fetch import extract_archive

    link = tarfile.TarInfo("p/passwd.sol")
    link.type = tarfile.SYMTYPE
    link.linkname = "/etc/passwd"
    ok = tarfile.TarInfo("p/A.sol")
    ok.size = 3
    n = extract_archive(_tar([(link, None), (ok, b"abc")]), "x.tar", tmp_path / "out", max_files=10, max_bytes=1000)
    assert n == 1
    assert not (tmp_path / "out/p/passwd.sol").exists()


def test_zip_bomb_stops_at_cap(tmp_path):
    from ct_api.errors import ScanError
    from ct_worker.fetch import extract_archive

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.sol", b"0" * 5_000_000)
    with pytest.raises(ScanError) as exc:
        extract_archive(buf.getvalue(), "x.zip", tmp_path / "out", max_files=10, max_bytes=1_000_000)
    assert exc.value.code == "repo_too_large"


def test_archive_file_count_cap(tmp_path):
    from ct_api.errors import ScanError
    from ct_worker.fetch import extract_archive

    data = make_tarball({f"f{i}.sol": "x" for i in range(20)})
    with pytest.raises(ScanError) as exc:
        extract_archive(data, "x.tar.gz", tmp_path / "out", max_files=5, max_bytes=10_000)
    assert exc.value.code == "too_many_files"


# --- Pre-clone checks --------------------------------------------------------------


_RealClient = httpx.Client


def _github(size_kb=100, files=10, truncated=False, status=200, headers=None, private=False):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if status != 200:
            return httpx.Response(status, headers=headers or {}, json={"message": "nope"})
        if path == "/repos/o/r":
            return httpx.Response(200, json={"full_name": "o/r", "size": size_kb, "private": private,
                                             "default_branch": "main"})
        if path.startswith("/repos/o/r/commits/"):
            return httpx.Response(200, json={"sha": "a" * 40, "commit": {"tree": {"sha": "t" * 40}}})
        if path.startswith("/repos/o/r/git/trees/"):
            return httpx.Response(200, json={"truncated": truncated,
                                             "tree": [{"type": "blob"}] * files + [{"type": "tree"}]})
        return httpx.Response(404)

    return _RealClient(transport=httpx.MockTransport(handler))


def _precheck(client):
    from ct_api.sources import github_precheck, parse_repo_url

    return github_precheck(parse_repo_url("o/r"), "", max_size_mb=10, max_files=100, client=client)


def test_precheck_ok():
    info = _precheck(_github())
    assert info.commit_sha == "a" * 40 and info.file_count == 10 and info.default_branch == "main"


@pytest.mark.parametrize(
    "kwargs,code",
    [
        ({"size_kb": 2_000_000}, "repo_too_large"),  # a 2 GB monorepo fails before cloning
        ({"files": 101}, "too_many_files"),
        ({"truncated": True}, "too_many_files"),
        ({"status": 404}, "repo_not_found"),
        ({"status": 403, "headers": {"x-ratelimit-remaining": "0"}}, "github_rate_limited"),
        ({"status": 429}, "github_rate_limited"),
    ],
)
def test_precheck_refuses(kwargs, code):
    from ct_api.errors import ScanError

    with pytest.raises(ScanError) as exc:
        _precheck(_github(**kwargs))
    assert exc.value.code == code


def test_private_repo_needs_paid_plan(tmp_path, monkeypatch):
    from ct_api import sources
    from ct_worker.runner import execute

    monkeypatch.setattr(sources.httpx, "Client", lambda **k: _github(private=True))
    job = {"workdir": str(tmp_path), "source_kind": "git", "repo": {"provider": "github", "owner": "o", "name": "r"},
           "ref": "", "allow_private": False, "options": {},
           "limits": {"max_repo_size_mb": 10, "max_repo_files": 100, "clone_timeout_seconds": 5,
                      "max_scan_files_in_scope": 10}}
    from ct_api.errors import ScanError

    with pytest.raises(ScanError) as exc:
        execute(job)
    assert exc.value.code == "plan_required"
    assert not (tmp_path / "head").exists()


def test_zip_symlink_skipped(tmp_path):
    from ct_worker.fetch import extract_archive

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        link = zipfile.ZipInfo("p/link.sol")
        link.external_attr = (0o120777) << 16
        zf.writestr(link, "/etc/passwd")
        zf.writestr("p/A.sol", "contract A {}")
    n = extract_archive(buf.getvalue(), "x.zip", tmp_path / "out", max_files=10, max_bytes=10_000)
    assert n == 1 and not (tmp_path / "out/p/link.sol").exists()
