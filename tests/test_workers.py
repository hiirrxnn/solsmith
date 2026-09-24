"""Pool workers must die with the process that started them.

On 2026-09-24 this machine held 76 orphaned pool workers from killed runs, the oldest
three days old; four were mid-contract and still spending the LLM quota. This kills a
pool's owner with SIGKILL -- the case no handler in the parent can see -- and checks the
workers follow.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

OWNER = textwrap.dedent("""
    import sys, time
    sys.path.insert(0, {root!r})
    from solsmith.workers import worker_pool

    def busy(_):
        import os
        print(os.getpid(), flush=True)
        time.sleep(600)          # a contract that would outlive its owner

    if __name__ == "__main__":
        with worker_pool(2) as pool:
            futures = [pool.submit(busy, i) for i in range(2)]
            time.sleep(600)
""")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def test_workers_exit_when_their_owner_is_killed(tmp_path):
    script = tmp_path / "owner.py"
    script.write_text(OWNER.format(root=str(ROOT)))
    owner = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, text=True)
    try:
        workers = [int(owner.stdout.readline()) for _ in range(2)]
        assert all(_alive(p) for p in workers)
        os.kill(owner.pid, signal.SIGKILL)
        owner.wait(timeout=10)
        deadline = time.time() + 15
        while time.time() < deadline and any(_alive(p) for p in workers):
            time.sleep(0.5)
        survivors = [p for p in workers if _alive(p)]
        assert not survivors, f"workers {survivors} outlived their SIGKILLed owner"
    finally:
        for p in locals().get("workers", []):
            if _alive(p):
                os.kill(p, signal.SIGKILL)
