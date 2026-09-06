"""The RQ4 table's arithmetic, tested on synthetic arms.

This is the code that turns seven corpus runs into the number a thesis quotes, and it had
no test. The specific thing it must get right is comparability: a per-contract wall-clock
timeout is machine load, not an ablation effect, and it looks exactly like one. On the
first reentrancy sweep it made the *complete* system appear to plan less than every
ablation of it.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from run_ablation import comparable, delta, effort_over, funnel_over, report


def _row(name, stage="verified", rounds=2, accepted=1, error="", reasons=(),
         unsound=0, unchecked=0, conflicts=0, tiers=("T2_FUZZ",)):
    return {"path": f"corpus/{name}", "stage": stage, "rounds": rounds,
            "accepted": accepted, "error": error, "reject_reasons": list(reasons),
            "unsound": unsound, "unchecked": unchecked,
            "conflicts_ignored": conflicts, "tiers": list(tiers), "seconds": 1.0,
            "label": "reentrancy", "runtime_delta": 0, "findings_before": 1,
            "findings_after": 0, "resolved": [], "contract": "C"}


def _arm(rows, ablation="full"):
    return {"summary": {"ablation": ablation}, "rows": rows}


# ------------------------------------------------------------------ comparability

def test_a_contract_that_timed_out_in_any_arm_is_dropped_from_all():
    """The bug this exists to prevent, in its exact shape."""
    fast = [_row("a"), _row("slow")]
    slow = [_row("a"), _row("slow", stage="compiled", rounds=0, accepted=0,
                            error="timeout: exceeded 300s")]
    keep, dropped = comparable({"full": _arm(slow), "no_planner": _arm(fast)})
    assert keep == {"a"}
    assert "slow" in dropped
    assert "full" in dropped["slow"]


def test_a_deterministic_failure_is_not_dropped():
    """A contract Slither cannot parse fails identically in every arm.

    Dropping those too would shrink the comparison for no reason -- they are a property
    of the corpus, and they are already outside `planned` in every column.
    """
    rows = [_row("a"), _row("unparseable", stage="discovered", rounds=0, accepted=0,
                            error="slither could not parse this contract (AssertionError)")]
    keep, dropped = comparable({"full": _arm(rows), "no_planner": _arm(rows)})
    assert keep == {"a", "unparseable"}
    assert dropped == {}


def test_the_funnel_is_recounted_over_the_kept_contracts_only():
    rows = [_row("a", stage="verified"), _row("b", stage="planned", accepted=0),
            _row("c", stage="compiled", rounds=0, accepted=0)]
    f = funnel_over(_arm(rows), {"a", "b"})
    assert f["verified"] == 1
    assert f["planned"] == 2        # cumulative: verified implies planned
    assert f["compiled"] == 2       # `c` was excluded, so it does not count here


def test_effort_separates_attempts_from_no_ops():
    """`attempts` is the denominator of survival, so a no-op must not inflate it."""
    rows = [_row("a", rounds=5, reasons=["patcher no-op", "patcher no-op",
                                         "equivalence: exploit not closed"])]
    e = effort_over(_arm(rows), {"a"})
    assert e["rounds"] == 5
    assert e["no_op"] == 2
    assert e["attempts"] == 3


def test_delta_reads_as_a_dash_when_nothing_moved():
    assert delta(22, 22) == "--"
    assert delta(20, 22) == "-2"
    assert delta(25, 22) == "+3"


# ------------------------------------------------------------------ the rendered table

def _two_arm_report(**no_outer_kw):
    return report({
        "full": _arm([_row("a"), _row("b")], "full"),
        "no_outer_loop": _arm([_row("a", **no_outer_kw), _row("b")], "no_outer_loop"),
    }, "deterministic")


def test_an_acceptance_weakening_arm_is_marked_not_comparable():
    """Its `verified` column counts a weaker claim, and the table must say so."""
    text = _two_arm_report(accepted=2, unsound=1)
    row = next(ln for ln in text.splitlines() if "`no_outer_loop`" in ln)
    assert "n/c" in row, row


def test_a_refuted_acceptance_is_reported_and_an_undecided_one_is_not_folded_in():
    text = _two_arm_report(accepted=3, unsound=1, unchecked=2)
    assert "1 patches the oracle refutes" in text
    assert "2 it accepted are undecided rather than wrong" in text


def test_the_dropped_contracts_are_named_in_the_table():
    text = report({
        "full": _arm([_row("a"), _row("slow", error="timeout: exceeded 600s")], "full"),
        "no_planner": _arm([_row("a"), _row("slow")], "no_planner"),
    }, "deterministic")
    assert "1 contract(s) excluded" in text
    assert "slow" in text


def test_no_symbolic_says_the_corpus_cannot_exercise_it_when_t3_never_fired():
    """An empty row would read as "tier 3 contributes nothing"."""
    text = report({
        "full": _arm([_row("a", tiers=["T2_FUZZ"])], "full"),
        "no_symbolic": _arm([_row("a", tiers=["T2_FUZZ"])], "no_symbolic"),
    }, "deterministic")
    assert "cannot differ on this corpus" in text
