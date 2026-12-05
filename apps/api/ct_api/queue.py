"""The scan queue. RQ on Redis; the worker consumes ``scans``."""

from __future__ import annotations

import uuid
from typing import Protocol

from .settings import get_settings

QUEUE_NAME = "scans"
JOB_PATH = "ct_worker.jobs.run_scan"


class ScanQueue(Protocol):
    def enqueue_scan(self, scan_id: uuid.UUID) -> None: ...


class RQScanQueue:
    def __init__(self, redis_url: str) -> None:
        from redis import Redis
        from rq import Queue

        self._queue = Queue(QUEUE_NAME, connection=Redis.from_url(redis_url))

    def enqueue_scan(self, scan_id: uuid.UUID) -> None:
        settings = get_settings()
        # The worker enforces the scan timeout itself by killing the scan's
        # process group; the RQ timeout is a backstop above it. The job id is
        # the scan id, so re-enqueueing a scan never creates a second job.
        self._queue.enqueue(
            JOB_PATH,
            str(scan_id),
            job_id=f"scan-{scan_id}",
            job_timeout=settings.scan_timeout_seconds + 120,
            result_ttl=3600,
            failure_ttl=7 * 24 * 3600,
        )


_queue: ScanQueue | None = None


def get_queue() -> ScanQueue:
    global _queue
    if _queue is None:
        _queue = RQScanQueue(get_settings().redis_url)
    return _queue
