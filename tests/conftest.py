"""Shared fixtures, and a guard against one class of order-dependent failure.

`importlib.reload(solsmith.config)` rebinds `cfg.CONFIG` to a **new** object. Every
module that did `from ..config import CONFIG` -- `agents/patcher.py` among them -- keeps
the old one. Nothing raises, and the two disagree from then on.

The damage lands somewhere else entirely. `test_retries_are_bounded` sets
`cfg.CONFIG.llm.max_retries = 3` and asserts the agent stopped after three attempts; the
agent reads its own `CONFIG`, still holding the default 5, and the test fails with
`assert 5 == 3` while pointing at code that is correct. The two tests that reload both
`skip` when a real `.env` is present, so on a developer machine with credentials the
suite is green and on a fresh clone -- an examiner reproducing the results -- two
unrelated tests fail. A suite whose outcome depends on an untracked file is not a
reproducibility claim.

So this file provides the safe way to reload, and a guard that fails the test which
*splits* the singleton rather than the one that later trips over it.
"""
from __future__ import annotations

import importlib
import os
import pathlib

import pytest

import solsmith.config as _cfg

# Captured at collection, before any test can reload the module. This is the object every
# `from ..config import CONFIG` in the package is holding.
_CANONICAL = _cfg.CONFIG

# Put the venv's bin on PATH for the whole session.
#
# Slither shells out to `solc` by name. In a shell where the venv is not activated it is
# not found, and the suite does not fail cleanly: two tests error and **thirty quietly
# skip**, so the run reports "616 passed, 30 skipped" and looks like a pass. The same
# suite is 646 passed / 2 skipped one `export` later. A result that depends on how the
# shell was set up is the defect this file already exists for -- it was an untracked
# `.env` last time and it is PATH now.
_VENV_BIN = pathlib.Path(__file__).resolve().parents[1] / ".venv" / "bin"
if _VENV_BIN.is_dir():
    os.environ["PATH"] = f"{_VENV_BIN}{os.pathsep}{os.environ.get('PATH', '')}"


@pytest.fixture
def reloaded_config():
    """Reload `solsmith.config`, then restore the identity the rest of the package holds.

    Yields a callable that performs the reload, so a test can write to `.env` first and
    reload once the file is in place. The teardown reloads a final time -- to clear
    whatever the test put in the environment -- and then rebinds `cfg.CONFIG` back to the
    canonical object, which is the step a plain `importlib.reload` in a `finally` misses.
    """
    def _reload():
        importlib.reload(_cfg)
        return _cfg

    try:
        yield _reload
    finally:
        importlib.reload(_cfg)
        _cfg.CONFIG = _CANONICAL


@pytest.fixture(autouse=True)
def _config_singleton_stays_shared():
    """Attribute a split singleton to the test that caused it.

    Repairs the binding as well as reporting it: leaving it split would cascade into
    every later test that configures the pipeline through `CONFIG`, and a run reporting
    one real defect beats a run reporting nine consequences of it.
    """
    yield
    if _cfg.CONFIG is not _CANONICAL:
        _cfg.CONFIG = _CANONICAL
        pytest.fail(
            "this test left solsmith.config.CONFIG bound to a different object than the "
            "one the package imported -- almost always an importlib.reload without a "
            "matching restore. Use the `reloaded_config` fixture, which puts it back."
        )
