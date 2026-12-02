"""Run the scan worker: ``python -m ct_worker``."""

from __future__ import annotations

import logging
import threading
import time

from redis import Redis
from rq import Queue, Worker

from ct_api.queue import QUEUE_NAME
from ct_api.settings import get_settings

from .jobs import reap_stale


def _reaper(interval: int = 60) -> None:
    log = logging.getLogger("ct_worker.reaper")
    while True:
        try:
            n = reap_stale()
            if n:
                log.warning("marked %d stale scans failed", n)
        except Exception:
            log.exception("reaper failed")
        time.sleep(interval)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    settings = get_settings()
    conn = Redis.from_url(settings.redis_url)
    threading.Thread(target=_reaper, daemon=True).start()
    Worker([Queue(QUEUE_NAME, connection=conn)], connection=conn).work()


if __name__ == "__main__":
    main()
