import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.agents.graph import RoundRecord, is_oscillating, is_stagnant


def test_oscillation_detected_on_repeated_feedback():
    h = [RoundRecord(1, digest="compiled=False|Error (2333): x undeclared"),
         RoundRecord(2, digest="compiled=False|Error (2333): x undeclared")]
    assert is_oscillating(h, tau=0.92)


def test_no_oscillation_when_feedback_changes():
    h = [RoundRecord(1, digest="compiled=False|Error (2333): x undeclared"),
         RoundRecord(2, digest="compiled=True|pass=3/5|testWithdraw: assertion failed")]
    assert not is_oscillating(h, tau=0.92)


def test_stagnation_after_n_non_improving_rounds():
    h = [RoundRecord(1, objective=0.5), RoundRecord(2, objective=0.5),
         RoundRecord(3, objective=0.4)]
    assert is_stagnant(h, n=2)


def test_improvement_resets_stagnation():
    h = [RoundRecord(1, objective=0.2), RoundRecord(2, objective=0.5),
         RoundRecord(3, objective=0.9)]
    assert not is_stagnant(h, n=2)
