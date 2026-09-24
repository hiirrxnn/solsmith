"""Process pools whose workers die with the process that started them.

`ProcessPoolExecutor` spawns workers that outlive a killed parent. Kill a corpus run --
Ctrl-C, a closed terminal, a scheduler stopping a step -- and each worker either finishes
the contract it holds, still calling the LLM API and still compiling, or, if idle, blocks
forever on a queue whose other end is gone. On 2026-09-24 this machine held **76** of
them, the oldest three days old, and four were still spending the LLM quota a relaunched
campaign needed.

`worker_pool` gives each worker a watchdog thread that exits the process once its parent
has gone. It covers SIGKILL, which no signal handler in the parent can.
"""
from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ProcessPoolExecutor

POLL_S = 2.0


def _exit_when_orphaned(parent_pid: int) -> None:
    def watch() -> None:
        while True:
            # Re-parented (to launchd/init, or a subreaper) means the pool's owner died.
            if os.getppid() != parent_pid:
                os._exit(1)
            time.sleep(POLL_S)

    threading.Thread(target=watch, name="orphan-watchdog", daemon=True).start()


def worker_pool(max_workers: int) -> ProcessPoolExecutor:
    """A ProcessPoolExecutor whose workers exit once the calling process is gone."""
    return ProcessPoolExecutor(max_workers=max_workers, initializer=_exit_when_orphaned,
                               initargs=(os.getpid(),))
