"""A scan child that never finishes, for the timeout test (spawn-importable)."""

import os
import subprocess
import time
from pathlib import Path


def hang(job, memory_limit_mb):
    os.setsid()
    p = subprocess.Popen(["sleep", "300"])
    Path(job["workdir"], "grandchild.pid").write_text(str(p.pid))
    time.sleep(300)
