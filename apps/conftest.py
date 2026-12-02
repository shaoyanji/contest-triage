"""Shared fixtures for the API and worker tests.

The app runs against a throwaway SQLite database; the queue runs jobs inline
through the real worker code, with the engine in-process instead of a child.
Skipped entirely when the SaaS dependencies are not installed, so the engine's
own CI matrix is unaffected.
"""

from __future__ import annotations

import gzip
import io
import tarfile
import uuid

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

VAULT_SOL = """// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

/// @notice Simple vault.
/// @dev invariant: totalAssets >= sum of all balances
contract Vault {
    address public owner;
    uint256 public totalAssets;
    mapping(address => uint256) public balanceOf;

    modifier onlyOwner() {
        require(msg.sender == owner, "not owner");
        _;
    }

    function deposit(uint256 amount) external {
        require(amount > 0, "zero");
        balanceOf[msg.sender] += amount;
        totalAssets += amount;
    }

    function withdraw(uint256 amount) external {
        require(balanceOf[msg.sender] >= amount, "insufficient");
        balanceOf[msg.sender] -= amount;
        totalAssets -= amount;
    }

    function sweep(address to) external {
        payable(to).transfer(address(this).balance);
    }

    function setOwner(address next) external onlyOwner {
        owner = next;
    }
}
"""


def make_tarball(files: dict[str, str], top: str = "project") -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tf:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    # mtime=0 so identical inputs give identical bytes (idempotency tests).
    return gzip.compress(raw.getvalue(), mtime=0)


class InlineQueue:
    """Runs each job immediately through ``ct_worker.jobs.run_scan``."""

    def __init__(self) -> None:
        self.enqueued: list[uuid.UUID] = []
        self.run = True
        self.fail = False

    def enqueue_scan(self, scan_id: uuid.UUID) -> None:
        if self.fail:
            raise ConnectionError("redis down")
        self.enqueued.append(scan_id)
        if self.run:
            from ct_worker import jobs

            jobs.run_scan(str(scan_id))


def run_in_process(job, timeout, memory_limit_mb=0):
    from ct_worker.runner import RunOutcome, execute
    from ct_api.errors import ScanError

    try:
        return RunOutcome(ok=True, result=execute(job))
    except ScanError as exc:
        return RunOutcome(ok=False, error=exc.to_dict())


@pytest.fixture
def settings_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'ct.db'}")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:1/0")
    monkeypatch.setenv("SCRATCH_DIR", str(tmp_path / "scratch"))
    monkeypatch.setenv("GITHUB_TOKEN", "")
    for name in ("GITHUB_APP_ID", "GITHUB_APP_PRIVATE_KEY", "GITHUB_WEBHOOK_SECRET", "CLERK_ISSUER",
                 "CLERK_JWKS_URL", "STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET"):
        monkeypatch.delenv(name, raising=False)
    from ct_api import db as dbmod
    from ct_api.settings import get_settings

    get_settings.cache_clear()
    dbmod.get_engine.cache_clear()
    dbmod.get_sessionmaker.cache_clear()
    yield
    dbmod.get_engine().dispose()
    get_settings.cache_clear()
    dbmod.get_engine.cache_clear()
    dbmod.get_sessionmaker.cache_clear()


@pytest.fixture
def db(settings_env):
    from ct_api.db import get_engine, get_sessionmaker
    from ct_api.models import Base

    Base.metadata.create_all(get_engine())
    session = get_sessionmaker()()
    yield session
    session.close()


@pytest.fixture
def queue(db, monkeypatch):
    from ct_worker import jobs

    monkeypatch.setattr(jobs, "RUNNER", run_in_process)
    return InlineQueue()


@pytest.fixture
def make_org(db):
    from ct_api import dal
    from ct_api.models import Org

    def _make(name: str = "Acme", plan: str = "pro") -> tuple[uuid.UUID, str]:
        org = Org(name=name, slug=f"{name.lower()}-{uuid.uuid4().hex[:8]}", plan=plan)
        db.add(org)
        db.flush()
        _, key = dal.create_api_key(org.id, db, "test")
        db.commit()
        return org.id, key

    return _make


@pytest.fixture
def client(db, queue):
    from fastapi.testclient import TestClient

    from ct_api.main import create_app
    from ct_api.queue import get_queue

    app = create_app()
    app.dependency_overrides[get_queue] = lambda: queue
    with TestClient(app) as c:
        yield c


@pytest.fixture
def upload_scan(client):
    def _upload(key: str, files: dict[str, str] | None = None, *, idem: str | None = None, **form) -> dict:
        data = make_tarball(files or {"src/Vault.sol": VAULT_SOL})
        headers = {"Authorization": f"Bearer {key}"}
        if idem:
            headers["Idempotency-Key"] = idem
        r = client.post(
            "/v1/scans",
            headers=headers,
            files={"file": ("project.tar.gz", data, "application/gzip")},
            data={k: str(v).lower() for k, v in form.items()},
        )
        assert r.status_code == 202, r.text
        return r.json()

    return _upload
