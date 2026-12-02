"""Fetching a scan's source into a private scratch directory.

Every scan gets its own directory, created by the caller with ``mkdtemp``, so
two concurrent scans of the same repo never share a checkout. Size and file
count are checked before anything is downloaded where the provider allows it,
and checked again on disk afterwards.
"""

from __future__ import annotations

import base64
import io
import os
import stat
import subprocess
import tarfile
import zipfile
from pathlib import Path, PurePosixPath

from ct_api import errors
from ct_api.errors import ScanError


def _git_env(home: Path, token: str = "") -> dict[str, str]:
    config = [
        # Symlinks are checked out as plain files: a repo must never be able
        # to point the engine (and its excerpts) at a file on the worker.
        ("core.symlinks", "false"),
        ("protocol.allow", "never"),
        ("protocol.https.allow", "always"),
        ("advice.detachedHead", "false"),
    ]
    if token:
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        # Passed through the environment, never argv, so it does not show up
        # in a process listing.
        config.append(("http.https://github.com/.extraheader", f"AUTHORIZATION: basic {basic}"))
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_LFS_SKIP_SMUDGE": "1",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_COUNT": str(len(config)),
    }
    for n, (k, v) in enumerate(config):
        env[f"GIT_CONFIG_KEY_{n}"] = k
        env[f"GIT_CONFIG_VALUE_{n}"] = v
    return env


def _git(args: list[str], cwd: Path, env: dict[str, str], timeout: float) -> str:
    try:
        proc = subprocess.run(
            ["git", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired as exc:
        raise ScanError(errors.TIMEOUT, f"git {args[0]} timed out after {timeout:.0f}s") from exc
    if proc.returncode != 0:
        err = (proc.stderr or "").strip().splitlines()
        tail = err[-1] if err else f"exit {proc.returncode}"
        raise ScanError(errors.CLONE_FAILED, f"git {args[0]} failed: {tail[:300]}")
    return proc.stdout.strip()


def clone(
    clone_url: str,
    target: str,
    dest: Path,
    *,
    home: Path,
    token: str = "",
    timeout: float = 120.0,
) -> str:
    """Shallow-fetch exactly one commit (or ref) into ``dest``. Returns the sha."""
    dest.mkdir(parents=True, exist_ok=False)
    home.mkdir(parents=True, exist_ok=True)
    env = _git_env(home, token)
    _git(["init", "-q"], dest, env, 30)
    _git(["remote", "add", "origin", clone_url], dest, env, 30)
    _git(["fetch", "-q", "--depth", "1", "--no-tags", "origin", target or "HEAD"], dest, env, timeout)
    _git(["checkout", "-q", "FETCH_HEAD"], dest, env, 60)
    return _git(["rev-parse", "HEAD"], dest, env, 30)


def measure(root: Path) -> tuple[int, int]:
    """(files, bytes) under ``root``, excluding ``.git``."""
    files = total = 0
    for dirpath, dirnames, filenames in os.walk(root):
        if ".git" in dirnames:
            dirnames.remove(".git")
        for name in filenames:
            files += 1
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return files, total


def enforce_on_disk(root: Path, *, max_files: int, max_bytes: int) -> None:
    files, total = measure(root)
    if files > max_files:
        raise ScanError(errors.TOO_MANY_FILES, f"source has {files} files; the limit is {max_files}")
    if total > max_bytes:
        raise ScanError(
            errors.REPO_TOO_LARGE,
            f"source is {total / 1e6:.0f} MB on disk; the limit is {max_bytes / 1e6:.0f} MB",
        )


def _safe_relpath(name: str) -> PurePosixPath | None:
    p = PurePosixPath(name.replace("\\", "/"))
    if p.is_absolute() or any(part in ("..", "") for part in p.parts if part != "."):
        return None
    parts = [part for part in p.parts if part != "."]
    if not parts:
        return None
    return PurePosixPath(*parts)


def extract_archive(data: bytes, filename: str, dest: Path, *, max_files: int, max_bytes: int) -> int:
    """Extract an uploaded archive, refusing anything that escapes ``dest``.

    Only regular files are written: symlinks, hard links and devices are
    skipped. Limits are enforced while extracting, so a zip bomb stops at the
    cap rather than after filling the disk.
    """
    dest.mkdir(parents=True, exist_ok=False)
    written = files = 0

    def _write(rel: PurePosixPath, stream: io.BufferedIOBase | None) -> None:
        nonlocal written, files
        if stream is None:
            return
        files += 1
        if files > max_files:
            raise ScanError(errors.TOO_MANY_FILES, f"archive has more than {max_files} files")
        out = dest / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "wb") as fh:
            while chunk := stream.read(1 << 16):
                written += len(chunk)
                if written > max_bytes:
                    raise ScanError(
                        errors.REPO_TOO_LARGE,
                        f"archive expands past {max_bytes / 1e6:.0f} MB",
                    )
                fh.write(chunk)

    lower = filename.lower()
    try:
        if lower.endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    mode = info.external_attr >> 16
                    if stat.S_IFMT(mode) and not stat.S_ISREG(mode):
                        continue
                    rel = _safe_relpath(info.filename)
                    if rel is None:
                        raise ScanError(errors.UPLOAD_INVALID, f"unsafe path in archive: {info.filename!r}")
                    with zf.open(info) as stream:
                        _write(rel, stream)
        else:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
                for member in tf:
                    if not member.isreg():
                        continue
                    rel = _safe_relpath(member.name)
                    if rel is None:
                        raise ScanError(errors.UPLOAD_INVALID, f"unsafe path in archive: {member.name!r}")
                    _write(rel, tf.extractfile(member))
    except (tarfile.TarError, zipfile.BadZipFile, EOFError, OSError) as exc:
        raise ScanError(errors.UPLOAD_INVALID, f"could not read archive: {exc.__class__.__name__}") from exc
    return files


def single_top_dir(root: Path) -> Path:
    """Archives usually wrap everything in one folder; scan inside it."""
    entries = [p for p in root.iterdir()]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return root
