"""Data files resolve against the checkout, not the working directory.

Every one of these was a bare relative path. From the repo root that is correct -- where
every experiment and test ran -- so nothing failed. From anywhere else `.ess-priors.json`
was missing, `PriorSet.load` returned an empty set, every gas pattern scored zero, and the
planner picked repairs at every alpha: the trade-off the thesis is about, switched off by
the directory `solsmith serve` happened to be started in.
"""
from __future__ import annotations

import os

import pytest

from solsmith import paths
from solsmith.kg.priors import DEFAULT_PATH, PriorSet


def test_the_paths_do_not_depend_on_the_working_directory(tmp_path, monkeypatch):
    before = (paths.KG_INDEX, paths.ESS_PRIORS, paths.MODEL_PRICES)
    monkeypatch.chdir(tmp_path)
    import importlib

    importlib.reload(paths)
    assert (paths.KG_INDEX, paths.ESS_PRIORS, paths.MODEL_PRICES) == before
    assert all(p.is_absolute() for p in before)


def test_the_committed_priors_are_found_from_anywhere(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert DEFAULT_PATH == paths.ESS_PRIORS
    assert paths.ESS_PRIORS.exists(), "the committed priors file is not where it points"
    assert PriorSet.load(), "loaded no priors from outside the repo root"
    assert os.getcwd() == str(tmp_path)


def test_an_unknown_patcher_is_refused_before_any_work(tmp_path):
    """It used to fall through `.get(kind, PatcherAgent)` to the LLM patcher. The input
    path here does not exist, so a ValueError rather than FileNotFoundError also proves
    the check runs before the file is read."""
    from solsmith.optimise import optimise

    with pytest.raises(ValueError, match="unknown patcher 'determinstic'"):
        optimise(tmp_path / "absent.sol", patcher_kind="determinstic")
