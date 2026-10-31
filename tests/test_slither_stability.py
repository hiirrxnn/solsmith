"""Slither is not a function of its input, and tier 1 must not depend on it being one.

`controlled-array-length` reports one finding or two on an unchanged `lucky_doubler`.
"""
from __future__ import annotations

from solsmith.verify import slither_delta as sd
from solsmith.verify.slither_delta import sampled_delta, security_delta, stable_delta


def _f(check="controlled-array-length", where="LuckyDoubler", impact="High"):
    return {"check": check, "impact": impact, "elements": [{"name": where}]}


ONE, TWO = [_f()], [_f(), _f()]


def test_one_run_a_side_is_exactly_security_delta():
    a, b = stable_delta([ONE], [TWO]), security_delta(ONE, TWO)
    assert (len(a.introduced), len(a.resolved), len(a.unchanged)) == (
        len(b.introduced), len(b.resolved), len(b.unchanged)) == (1, 0, 1)


def test_a_finding_the_baseline_reported_even_once_is_not_introduced():
    assert not stable_delta([ONE, TWO, ONE], [TWO]).has_regression


def test_a_finding_some_patched_runs_lack_is_not_introduced():
    assert not stable_delta([ONE], [TWO, ONE, TWO]).has_regression


def test_a_finding_every_patched_run_has_and_no_baseline_run_did_is_introduced():
    assert stable_delta([ONE, ONE], [TWO, TWO]).has_regression


def test_resolved_needs_every_baseline_run_and_no_patched_run():
    assert stable_delta([TWO, TWO], [ONE, ONE]).resolved
    assert not stable_delta([ONE, TWO], [ONE]).resolved            # flickered at baseline
    assert not stable_delta([TWO], [ONE, TWO]).resolved            # flickers on the patch


def test_a_round_that_moved_nothing_costs_no_extra_run(monkeypatch):
    calls = []
    monkeypatch.setattr(sd, "run_slither", lambda *a: calls.append(a) or ONE)
    sampled_delta([ONE], "x.sol", None, ONE)
    assert calls == []


def test_an_apparent_regression_is_sampled_again_before_it_counts(monkeypatch):
    runs = iter([ONE, TWO, ONE])                                   # flickers: not real
    monkeypatch.setattr(sd, "run_slither", lambda *a: next(runs))
    assert not sampled_delta([ONE], "x.sol", None, TWO).has_regression
    monkeypatch.setattr(sd, "run_slither", lambda *a: TWO)         # every run: real
    assert sampled_delta([ONE], "x.sol", None, TWO).has_regression
