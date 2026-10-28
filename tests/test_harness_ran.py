"""A harness that never ran is not a harness that passed.

forge reports a failed `setUp()` or `constructor()` as a result of its own and runs no
test. `_fuzz` read only `testDiff*` and `testAdv*` results, so a harness that could not be
deployed came back HOLDS, "4096 runs, no benign divergence" -- found on `smart_billions`,
whose harness had grown past the 30M deployment limit, 2026-10-28. Under STRICT that
accepts the round; under CONDITIONAL no actor succeeds, and the round is filed as an
exploit the repair failed to close.

The seeded workload's own assertion lives in `setUp`, and read as silence it inverted:
a gas rewrite that turned ordinary traffic away was accepted.
"""
from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

from solsmith.verify.equivalence import EquivalenceMode, EquivalenceVerifier, Outcome

C, S = EquivalenceMode.CONDITIONAL, EquivalenceMode.STRICT


def _fuzz(results: dict, tmp_path, monkeypatch, mode=S):
    out = json.dumps({"H": {"test_results": results}})
    monkeypatch.setattr(subprocess, "run",
                        lambda *a, **k: SimpleNamespace(stdout=out, stderr="", returncode=1))
    return EquivalenceVerifier(tmp_path)._fuzz(tmp_path / "H.t.sol", mode, None)


def test_a_harness_that_could_not_be_deployed_is_inconclusive(tmp_path, monkeypatch):
    r = _fuzz({"constructor()": {"status": "Failure", "reason": "EvmError: OutOfGas"}},
              tmp_path, monkeypatch)
    assert r.outcome is Outcome.INCONCLUSIVE
    assert "constructor()" in r.detail and "OutOfGas" in r.detail


def test_a_failed_setup_is_inconclusive(tmp_path, monkeypatch):
    for mode in (S, C):
        r = _fuzz({"setUp()": {"status": "Failure", "reason": "deploy failed"}},
                  tmp_path, monkeypatch, mode)
        assert r.outcome is Outcome.INCONCLUSIVE, mode


def test_a_seeded_workload_that_diverges_is_a_benign_violation(tmp_path, monkeypatch):
    r = _fuzz({"setUp()": {"status": "Failure",
                           "reason": "seed divergence: true != false"}},
              tmp_path, monkeypatch)
    assert r.outcome is Outcome.VIOLATED
    assert r.counterexample["locked_out"] is False


def test_no_differential_test_at_all_is_inconclusive(tmp_path, monkeypatch):
    r = _fuzz({}, tmp_path, monkeypatch)
    assert r.outcome is Outcome.INCONCLUSIVE and r.detail == "no differential test ran"


def test_a_harness_that_ran_still_holds(tmp_path, monkeypatch):
    r = _fuzz({"testDiff_f(uint256)": {"status": "Success"}}, tmp_path, monkeypatch)
    assert r.outcome is Outcome.HOLDS
