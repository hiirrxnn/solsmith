"""The recorded digest must describe the code that ran, not the tree at write time.

`stamp()` is called when an arm finishes writing -- an hour or more after it started --
and `pipeline_digest()` reads every `solsmith/**/*.py` from disk. So an edit landing
mid-sweep makes the artefact record a digest for code that never produced it. That is
worse than a missing stamp: `results_table.py` uses exactly this field to decide whether
two arms may be placed side by side, so a wrong value asserts a comparability nobody
checked, and the cross-arm banner stays quiet.

Long runs are the norm here, so "do not touch the tree while a sweep runs" is a
convention that will eventually be broken. This makes it a mechanism instead.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

import solsmith.eval.provenance as pr

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _unfrozen(monkeypatch):
    monkeypatch.setattr(pr, "_FROZEN", None)


def test_an_unfrozen_digest_follows_the_tree(monkeypatch):
    """The default is unchanged, so anything not running a sweep still sees current code."""
    values = iter(["before", "after"])
    monkeypatch.setattr(pr, "_compute_pipeline_digest", lambda: next(values))
    assert pr.pipeline_digest() == "before"
    assert pr.pipeline_digest() == "after"


def test_freezing_pins_the_digest_for_the_rest_of_the_process(monkeypatch):
    values = iter(["the-code-that-ran", "an-edit-landed", "another-edit"])
    monkeypatch.setattr(pr, "_compute_pipeline_digest", lambda: next(values))

    assert pr.freeze_pipeline_digest() == "the-code-that-ran"
    assert pr.pipeline_digest() == "the-code-that-ran", "the digest followed a later edit"
    assert pr.stamp("run_ablation.py")["pipeline_digest"] == "the-code-that-ran", (
        "stamp() bypassed the freeze, which is the only call site that matters")


@pytest.mark.parametrize("runner", ["scripts/run_corpus.py", "scripts/run_ablation.py"])
def test_every_long_runner_freezes_before_it_starts(runner):
    """A freeze nobody calls is the same defect one level up."""
    text = (ROOT / runner).read_text()
    assert "freeze_pipeline_digest" in text, f"{runner} never freezes its digest"
    body = re.search(r"def main\(\).*?:\n(.*?)\n\S", text, re.DOTALL)
    assert body and "freeze_pipeline_digest()" in body.group(1), (
        f"{runner} imports the freeze but does not call it at the top of main(), so the "
        f"digest is still whatever the tree says when the arm finishes")
