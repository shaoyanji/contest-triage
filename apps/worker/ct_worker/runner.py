"""The scan subprocess.

The engine runs in a child process in its own process group, with a memory
cap. The parent waits at most ``timeout`` seconds and then kills the whole
group, git included. A hung parse, a pathological regex or a stalled fetch
cannot hold a worker past the deadline.

The child never touches the database. It writes ``result.json`` into the
scan's scratch directory and the parent persists it.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import os
import signal
import traceback
from dataclasses import dataclass
from pathlib import Path

from ct_api import errors
from ct_api.errors import ScanError

EXCERPT_RADIUS = 8
MAX_EXCERPT_CHARS = 4_000


@dataclass
class RunOutcome:
    ok: bool
    result: dict | None = None
    error: dict | None = None


def _excerpt(root: Path, file: str, line: int) -> tuple[str, int]:
    path = (root / file).resolve()
    if root.resolve() not in path.parents:
        return "", 1
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return "", 1
    start = max(0, line - EXCERPT_RADIUS - 1)
    end = min(len(lines), line + EXCERPT_RADIUS)
    return "\n".join(lines[start:end])[:MAX_EXCERPT_CHARS], start + 1


def execute(job: dict) -> dict:
    """Fetch, scan and serialise. Runs inside the child process."""
    from contest_triage import KnownIssue, ScanOptions, Scope, Submission, scan

    from ct_api.reports import candidate_fields
    from ct_api.sources import RepoRef, github_precheck

    from .fetch import clone, enforce_on_disk, extract_archive, single_top_dir

    work = Path(job["workdir"])
    limits = job["limits"]
    max_bytes_on_disk = limits["max_repo_size_mb"] * 4 * 1024 * 1024
    meta: dict = {}

    if job["source_kind"] == "git":
        repo = RepoRef(**job["repo"])
        info = github_precheck(
            repo,
            job.get("ref", ""),
            token=job.get("token", ""),
            max_size_mb=limits["max_repo_size_mb"],
            max_files=limits["max_repo_files"],
            api_url=job.get("github_api_url", "https://api.github.com"),
        )
        if info.private and not job.get("allow_private", False):
            raise ScanError(errors.PLAN_REQUIRED, "private repositories need a paid plan")
        head = work / "head"
        sha = clone(
            repo.clone_url, info.commit_sha, head, home=work / "home",
            token=job.get("token", ""), timeout=limits["clone_timeout_seconds"],
        )
        meta.update(commit_sha=sha, private=info.private, default_branch=info.default_branch,
                    full_name=info.full_name)
    else:
        data = (work / "upload.bin").read_bytes()
        extract_archive(
            data, job["upload_name"], work / "head",
            max_files=limits["max_repo_files"], max_bytes=max_bytes_on_disk,
        )
        head = single_top_dir(work / "head")
    enforce_on_disk(head, max_files=limits["max_repo_files"], max_bytes=max_bytes_on_disk)

    base_root = None
    if job.get("base"):
        base = job["base"]
        base_root = work / "base"
        clone(
            RepoRef(**base["repo"]).clone_url, base["commit_sha"], base_root, home=work / "home",
            token=base.get("token", ""), timeout=limits["clone_timeout_seconds"],
        )
        enforce_on_disk(base_root, max_files=limits["max_repo_files"], max_bytes=max_bytes_on_disk)

    scope = Scope(root=head)
    in_scope = len(scope.files())
    if in_scope > limits["max_scan_files_in_scope"]:
        raise ScanError(
            errors.TOO_MANY_FILES,
            f"{in_scope} Solidity/Rust files in scope; the limit is {limits['max_scan_files_in_scope']}",
        )

    sup = job.get("suppressions", {})
    opts = job["options"]
    llm_limit = job.get("llm_limit")
    options = ScanOptions(
        comments=opts.get("comments", True),
        unguarded=opts.get("unguarded", True),
        llm=bool(opts.get("llm")) and llm_limit != 0,
        model=job.get("model", ""),
        llm_limit=llm_limit,
        known_issues=[
            KnownIssue(text=k["text"], source=k["source"], location=k["location"], keywords=tuple(k["keywords"]))
            for k in sup.get("known_issues", [])
        ],
        submissions=[Submission(**s) for s in sup.get("submissions", [])],
        base_root=base_root,
    )
    result = scan(scope, options)
    project = result.project

    invariants = project.invariants
    index: dict = {}
    inv_out: list[dict] = []
    for n, inv in enumerate(invariants):
        index.setdefault(inv, n)
        excerpt, start = _excerpt(head, inv.file, inv.line)
        inv_out.append({
            "kind": inv.kind.value, "file": inv.file, "line": inv.line, "column": inv.column,
            "function": inv.function, "contract": inv.contract, "expression": inv.expression,
            "message": inv.message, "source": inv.source, "raw": inv.raw,
            "excerpt": excerpt, "excerpt_start_line": start,
        })

    cand_out: list[dict] = []
    for cand in result.report.ranked():
        fields = candidate_fields(cand)
        fields["invariant_index"] = index.get(cand.invariant) if cand.invariant is not None else None
        cand_out.append(fields)

    diff = diff_md = None
    if result.diff is not None:
        result.diff.base_name = job["base"]["name"]
        result.diff.head_name = job["source_name"]
        diff = result.diff.to_dict()
        diff_md = result.diff.to_markdown()

    llm = result.llm.to_dict() if result.llm is not None else None
    return {
        "meta": meta,
        "file_count": len(project.files),
        "backends": project.backends(),
        "invariants": inv_out,
        "candidates": cand_out,
        "suppressions": result.report.suppressions,
        "actionable": len(result.report.actionable()),
        "diff": diff,
        "diff_markdown": diff_md,
        "llm": llm,
        "llm_invariants": len(result.llm.claims) if result.llm is not None else 0,
    }


def _child(job: dict, memory_limit_mb: int) -> None:
    os.setsid()
    if memory_limit_mb > 0:
        try:
            import resource

            limit = memory_limit_mb * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        except (ImportError, ValueError, OSError):
            pass
    out = Path(job["workdir"]) / "result.json"
    try:
        payload = {"ok": True, "result": execute(job)}
    except ScanError as exc:
        payload = {"ok": False, "error": exc.to_dict()}
    except MemoryError:
        payload = {"ok": False, "error": {"code": errors.REPO_TOO_LARGE, "message": "scan exceeded the worker memory limit"}}
    except Exception as exc:  # structured, never a bare traceback to the user
        payload = {
            "ok": False,
            "error": {"code": errors.ENGINE_ERROR, "message": f"{exc.__class__.__name__}: {str(exc)[:500]}"},
            "traceback": traceback.format_exc()[-4000:],
        }
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    tmp.replace(out)


def run_isolated(job: dict, timeout: float, memory_limit_mb: int = 0, *, target=None) -> RunOutcome:
    ctx = mp.get_context("spawn")
    proc = ctx.Process(target=target or _child, args=(job, memory_limit_mb), daemon=False)
    proc.start()
    proc.join(timeout)
    if proc.is_alive():
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.kill()
        proc.join(10)
        return RunOutcome(ok=False, error={"code": errors.TIMEOUT, "message": f"scan exceeded {timeout:.0f}s and was killed"})
    out = Path(job["workdir"]) / "result.json"
    if not out.exists():
        return RunOutcome(ok=False, error={"code": errors.ENGINE_ERROR, "message": f"scan process exited with code {proc.exitcode} and no result"})
    payload = json.loads(out.read_text(encoding="utf-8"))
    if payload.get("ok"):
        return RunOutcome(ok=True, result=payload["result"])
    return RunOutcome(ok=False, error=payload["error"])
