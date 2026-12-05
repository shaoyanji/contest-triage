"""Structured scan errors. The worker stores ``code`` and ``message``."""

from __future__ import annotations


class ScanError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


# Codes the API and worker can emit.
REPO_TOO_LARGE = "repo_too_large"
TOO_MANY_FILES = "too_many_files"
REPO_NOT_FOUND = "repo_not_found"
UNSUPPORTED_SOURCE = "unsupported_source"
CLONE_FAILED = "clone_failed"
UPLOAD_INVALID = "upload_invalid"
TIMEOUT = "timeout"
ENGINE_ERROR = "engine_error"
PLAN_REQUIRED = "plan_required"
WORKER_LOST = "worker_lost"
GITHUB_RATE_LIMITED = "github_rate_limited"
QUEUE_UNAVAILABLE = "queue_unavailable"
NO_SOURCE_FILES = "no_source_files"
