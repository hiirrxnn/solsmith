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
import shutil

import pytest

import solsmith.config as _cfg

# Captured at collection, before any test can reload the module. This is the object every
# `from ..config import CONFIG` in the package is holding.
_CANONICAL = _cfg.CONFIG

# The venv's bin is on PATH for the whole session because importing `solsmith` above put
# it there -- see `solsmith/__init__.py`. This used to be an inline copy here, one of
# three independent copies (conftest, `scripts/demo_preflight.sh`, `docs/DEMO.md`) none
# of which covered the others.
#
# Why it matters to the suite specifically: Slither shells out to `solc` by name, and
# without it two tests error and **thirty quietly skip**, so the run reports
# "616 passed, 30 skipped" and looks like a pass. The same suite is 646 passed /
# 2 skipped one `export` later. A result that depends on how the shell was set up is the
# defect this file already exists for -- it was an untracked `.env` last time.
assert shutil.which("solc"), (
    "solc is not on PATH and solsmith/__init__.py did not put it there; the suite would "
    "report thirty skips as a pass"
)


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


@pytest.fixture
def toolchain():
    """Skip a test that runs the real pipeline when forge, solc or Slither is missing.

    Two tests here drive `run_corpus.py` end to end and used to *pass* without Foundry:
    every contract failed at once on `FileNotFoundError: 'forge'`, which still produced a
    checkpoint and still produced a "measured" row -- so each proved nothing on exactly
    the machines that could not run it. A skip that names the missing tool is the honest
    result there.
    """
    from solsmith.doctor import require_toolchain

    try:
        require_toolchain()
    except RuntimeError as exc:
        pytest.skip(str(exc))

