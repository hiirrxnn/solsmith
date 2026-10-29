"""The scaffold every round compiles in."""
from __future__ import annotations

import os
import time

from solsmith.scaffold import make_project


def test_a_project_s_forge_std_is_dated_now(tmp_path):
    """Not the cache's own dates: macOS purges `$TMPDIR` files that look days unused, and
    a copy carrying the cache's took forge-std out from under every round in flight."""
    start = time.time() - 5
    root = make_project(tmp_path / "p", "pragma solidity ^0.8.20; contract X {}", "X.sol")
    test_sol = root / "lib" / "forge-std" / "src" / "Test.sol"
    assert test_sol.exists()
    assert os.stat(test_sol).st_mtime >= start
