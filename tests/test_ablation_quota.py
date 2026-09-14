"""An ablation arm that ran out of quota must not present as a measurement.

`run_corpus` has aborted on a spent daily quota since the first LLM sweep, because the
alternative is a complete artefact of zeros -- every stage 0%, every class 0% verified --
which reads as a catastrophic failure of the method rather than an experiment that never
ran. `run_ablation` reuses that module's worker and kept its own loop, so it inherited the
worker and not the guard.

An ablation is the worst place for that gap. The zero *is* the finding there: a
`no_feedback` row of zeros says "this mechanism contributes nothing", and a spent key
produces exactly that row.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def ablation():
    sys.path.insert(0, str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location(
        "run_ablation", ROOT / "scripts" / "run_ablation.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _rows(n: int, accepted: int = 1) -> list[dict]:
    return [{"path": f"c{i}.sol", "stage": "verified", "rounds": 1, "accepted": accepted,
             "runtime_delta": 0, "deploy_delta": 0, "findings_before": 1,
             "findings_after": 0, "reject_reasons": [], "tiers": [], "seconds": 1,
             "unsound": 0, "unchecked": 0, "conflicts_ignored": 0, "blacklisted": 0,
             "on_trial": 0, "error": None, "prompt_tokens": 0, "completion_tokens": 0,
             "usd_cost": None, "resolved": [], "notes": "", "contract": "C",
             "label": "", "ablation": "x"} for i in range(n)]


def test_run_arm_consults_the_quota_guard(ablation):
    """The loop, not just the import -- reusing `run_one` is what made this easy to miss."""
    import inspect

    src = inspect.getsource(ablation.run_arm)
    assert "quota_exhausted(rows)" in src, (
        "run_arm no longer checks the quota, so a spent key produces a complete arm of "
        "zeros instead of an abort")


def test_an_aborted_arm_is_announced_and_its_comparison_withheld(ablation):
    results = {
        "full": {"rows": _rows(3), "summary": {}},
        "no_feedback": {"rows": _rows(3), "summary": {}, "aborted_quota": True},
    }
    out = ablation.report(results, "llm")

    assert "Incomplete run" in out, "the table does not say an arm stopped early"
    assert "`no_feedback`" in out.split("Incomplete run")[1][:200], (
        "the banner does not name which arm was truncated")
    assert "| n/a |" in out, (
        "the aborted arm still shows a `vs full` delta computed from a partial corpus")


def test_a_complete_run_says_nothing_about_quota(ablation):
    """The banner must not appear on every table; a warning that is always on is noise."""
    results = {
        "full": {"rows": _rows(3), "summary": {}},
        "no_feedback": {"rows": _rows(3), "summary": {}},
    }
    out = ablation.report(results, "deterministic")
    assert "Incomplete run" not in out
    assert "| n/a |" not in out


def test_the_abort_is_not_confused_with_not_comparable(ablation):
    """`n/c` and `n/a` mean different things and the table must not merge them.

    `n/c` is "this arm checks something else, so its verified column counts a weaker
    claim" -- a property of the design. `n/a` is "this arm did not finish". Rendering a
    spent key as a methodological caveat is how a broken run gets read as a considered one.
    """
    results = {
        "full": {"rows": _rows(3), "summary": {}},
        "no_outer_loop": {"rows": _rows(3), "summary": {}},
    }
    assert "| n/c |" in ablation.report(results, "deterministic")
