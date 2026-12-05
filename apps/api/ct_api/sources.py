"""Where a scan's source comes from, and how big it is before we fetch it."""

from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

from . import errors
from .errors import ScanError

_GITHUB = re.compile(
    r"^(?:https?://)?(?:www\.)?github\.com/(?P<owner>[A-Za-z0-9-]{1,39})/(?P<name>[A-Za-z0-9._-]{1,100}?)(?:\.git)?/?$"
)
_SHORT = re.compile(r"^(?P<owner>[A-Za-z0-9-]{1,39})/(?P<name>[A-Za-z0-9._-]{1,100})$")
_REF = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")


@dataclass(frozen=True)
class RepoRef:
    provider: str
    owner: str
    name: str

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"

    @property
    def clone_url(self) -> str:
        return f"https://github.com/{self.owner}/{self.name}.git"

    @property
    def html_url(self) -> str:
        return f"https://github.com/{self.owner}/{self.name}"


def parse_repo_url(url: str) -> RepoRef:
    """Accept github.com URLs and ``owner/name``. Anything else is refused.

    Only GitHub is supported in v1 because it is the only provider whose size
    and file count we can check before cloning.
    """
    url = (url or "").strip()
    m = _GITHUB.match(url) or _SHORT.match(url)
    if not m or m.group("name") in (".", ".."):
        raise ScanError(
            errors.UNSUPPORTED_SOURCE,
            "repo_url must be a github.com repository URL or owner/name; "
            "other hosts can be scanned by uploading an archive",
        )
    return RepoRef(provider="github", owner=m.group("owner"), name=m.group("name"))


def validate_ref(ref: str) -> str:
    ref = (ref or "").strip()
    if not ref:
        return ""
    if not _REF.match(ref) or ".." in ref or ref.startswith("-"):
        raise ScanError(errors.UNSUPPORTED_SOURCE, f"invalid ref: {ref!r}")
    return ref


@dataclass(frozen=True)
class RepoInfo:
    full_name: str
    private: bool
    default_branch: str
    size_kb: int
    file_count: int
    commit_sha: str


def _check_rate_limit(r: httpx.Response) -> None:
    if r.status_code == 401:
        raise ScanError(errors.CLONE_FAILED, "GitHub rejected the configured token (401)")
    limited = r.status_code == 429 or (
        r.status_code == 403
        and (r.headers.get("x-ratelimit-remaining") == "0" or "rate limit" in r.text.lower())
    )
    if limited:
        raise ScanError(
            errors.GITHUB_RATE_LIMITED,
            "GitHub API rate limit hit while checking the repo; set GITHUB_TOKEN or install the GitHub App, then retry",
        )


def github_precheck(
    repo: RepoRef,
    ref: str,
    *,
    token: str = "",
    max_size_mb: int,
    max_files: int,
    api_url: str = "https://api.github.com",
    client: httpx.Client | None = None,
) -> RepoInfo:
    """Size, file count and commit for a repo, without cloning it.

    ``size`` from the repos endpoint is the packed repository size in KB. The
    recursive tree gives the file count at the ref; GitHub truncates trees
    above 100k entries, which is far over any cap we would set, so a truncated
    tree is refused outright.
    """
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    own = client is None
    client = client or httpx.Client(timeout=20.0)
    try:
        r = client.get(f"{api_url}/repos/{repo.full_name}", headers=headers)
        _check_rate_limit(r)
        if r.status_code in (403, 404, 451):
            raise ScanError(
                errors.REPO_NOT_FOUND,
                f"{repo.full_name} was not found, or it is private and the GitHub App is not installed on it",
            )
        r.raise_for_status()
        meta = r.json()
        size_kb = int(meta.get("size") or 0)
        if size_kb > max_size_mb * 1024:
            raise ScanError(
                errors.REPO_TOO_LARGE,
                f"{repo.full_name} is {size_kb / 1024:.0f} MB; the limit is {max_size_mb} MB",
            )
        target = ref or meta.get("default_branch") or "HEAD"
        c = client.get(f"{api_url}/repos/{repo.full_name}/commits/{target}", headers=headers)
        _check_rate_limit(c)
        if c.status_code in (404, 422):
            raise ScanError(errors.REPO_NOT_FOUND, f"ref {target!r} not found in {repo.full_name}")
        c.raise_for_status()
        commit = c.json()
        sha = commit["sha"]
        tree_sha = commit["commit"]["tree"]["sha"]
        t = client.get(
            f"{api_url}/repos/{repo.full_name}/git/trees/{tree_sha}",
            params={"recursive": "1"},
            headers=headers,
        )
        _check_rate_limit(t)
        t.raise_for_status()
        tree = t.json()
        files = sum(1 for e in tree.get("tree", []) if e.get("type") == "blob")
        if tree.get("truncated") or files > max_files:
            raise ScanError(
                errors.TOO_MANY_FILES,
                f"{repo.full_name} has more than {max_files} files at {target}",
            )
        return RepoInfo(
            full_name=meta.get("full_name") or repo.full_name,
            private=bool(meta.get("private")),
            default_branch=meta.get("default_branch") or "",
            size_kb=size_kb,
            file_count=files,
            commit_sha=sha,
        )
    except httpx.HTTPError as exc:
        raise ScanError(errors.CLONE_FAILED, f"GitHub API error: {exc.__class__.__name__}") from exc
    finally:
        if own:
            client.close()
