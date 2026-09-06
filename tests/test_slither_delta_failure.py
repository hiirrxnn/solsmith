"""A failed analysis must not read as a clean one.

`run_slither` returned `[]` for three different things: a contract with no findings, a
crash whose stdout would not parse, and a run reporting `success: false`. Only the first
is a measurement.

Which side of the delta the failure lands on decides how it lies:

* an empty **baseline** makes every finding in the patched source `introduced`, so a
  correct patch is rejected for a regression it did not cause;
* an empty **patched** result makes every pre-existing finding `resolved` -- the
  "27 findings resolved" line, manufactured out of a tool failure and shaped exactly like
  an excellent repair.

No committed run shows the signature, so this is latent. It is still worth a test,
because a defect that never fires is indistinguishable from one that fires silently.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.verify import slither_delta as sd


class _Proc:
    def __init__(self, stdout="", stderr=""):
        self.stdout, self.stderr = stdout, stderr


def _patch_run(monkeypatch, proc):
    monkeypatch.setattr(sd.subprocess, "run", lambda *a, **k: proc)


def test_unparseable_output_raises_rather_than_reporting_zero(monkeypatch):
    _patch_run(monkeypatch, _Proc(stdout="Traceback (most recent call last):",
                                  stderr="AssertionError"))
    with pytest.raises(sd.SlitherUnavailable, match="no JSON"):
        sd.run_slither(Path("Foo.sol"))


def test_a_reported_failure_raises(monkeypatch):
    _patch_run(monkeypatch, _Proc(stdout=json.dumps(
        {"success": False, "error": "solc exited with 1", "results": {}})))
    with pytest.raises(sd.SlitherUnavailable, match="reported failure"):
        sd.run_slither(Path("Foo.sol"))


def test_the_error_names_the_file_and_carries_the_reason(monkeypatch):
    """A raise nobody can diagnose is barely better than a silent zero."""
    _patch_run(monkeypatch, _Proc(stdout="", stderr="boom: unsupported pragma"))
    with pytest.raises(sd.SlitherUnavailable) as exc:
        sd.run_slither(Path("some/dir/Target.sol"))
    assert "Target.sol" in str(exc.value)
    assert "unsupported pragma" in str(exc.value)


def test_a_genuinely_clean_contract_still_returns_empty(monkeypatch):
    """The case the other three were being confused with."""
    _patch_run(monkeypatch, _Proc(stdout=json.dumps(
        {"success": True, "results": {"detectors": []}})))
    assert sd.run_slither(Path("Clean.sol")) == []


def test_findings_are_returned_when_slither_succeeds(monkeypatch):
    _patch_run(monkeypatch, _Proc(stdout=json.dumps(
        {"success": True, "results": {"detectors": [
            {"check": "reentrancy-eth", "impact": "High",
             "elements": [{"name": "withdraw"}]}]}})))
    found = sd.run_slither(Path("Bad.sol"))
    assert [f["check"] for f in found] == ["reentrancy-eth"]


# ------------------------------------------------------------------ the delta itself

def _finding(check, where, impact="High"):
    return {"check": check, "impact": impact, "elements": [{"name": where}]}


def test_an_empty_after_would_have_reported_everything_resolved():
    """Why the raise matters, stated as the delta it prevents.

    This is the shape a crashed analyser produced, and it is indistinguishable from a
    patch that fixed every finding in the contract.
    """
    before = [_finding("reentrancy-eth", "withdraw"),
              _finding("unchecked-send", "pay")]
    delta = sd.security_delta(before, [])
    assert len(delta.resolved) == 2, "the delta itself is right; the empty input was not"


def test_an_empty_before_would_have_reported_everything_introduced():
    after = [_finding("reentrancy-eth", "withdraw")]
    delta = sd.security_delta([], after)
    assert delta.has_regression
