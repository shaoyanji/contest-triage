"""API/worker tests need the SaaS dependencies; without them (the engine-only
CI jobs) everything under apps/ is skipped instead of failing to import."""

import importlib.util
import sys
from pathlib import Path

if all(importlib.util.find_spec(m) for m in ("fastapi", "sqlalchemy", "ct_api", "ct_worker")):
    sys.path.insert(0, str(Path(__file__).parent))
    from saas_fixtures import *  # noqa: F401,F403
else:
    collect_ignore_glob = ["*"]
