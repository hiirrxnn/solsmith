"""An arm that changed the work must not be reported as identical to the full system.

`identical_to` compared stage, rounds, accepted and runtime_delta, and the report called
a match "byte-identical to the full system across every contract" -- a stronger claim than
the check had made, and one it never actually consulted: the note was emitted whenever the
`verified` counts matched.

On the LLM feedback arm that was wrong in the way that matters. Both arms ran 98 rounds,
verified the same 23 contracts and agreed on every stage, while the full system produced
20 `patcher no-op` rounds against 10 and thirteen fewer benign divergences. That
difference *is* the mechanism's footprint, and it fell entirely outside what was being
compared. A null reported from a check that cannot see the mechanism is not a null.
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


def _arm(reasons_per_contract: list[list[str]]) -> dict:
    rows = []
    for i, reasons in enumerate(reasons_per_contract):
        rows.append({"path": f"c{i}.sol", "stage": "verified", "rounds": 3, "accepted": 1,
                     "runtime_delta": 0, "deploy_delta": 0, "findings_before": 1,
                     "findings_after": 0, "reject_reasons": reasons, "tiers": [],
                     "seconds": 1, "unsound": 0, "unchecked": 0, "conflicts_ignored": 0,
                     "blacklisted": 0, "on_trial": 0, "on_trial_floor": 0,
                     "blacklisted_patterns": {}, "on_trial_patterns": {},
                     "error": None, "prompt_tokens": 0, "completion_tokens": 0,
                     "usd_cost": None, "resolved": [], "notes": "", "contract": f"C{i}",
                     "label": "", "ablation": "x"})
    return {"rows": rows, "summary": {}}


def test_differing_rejection_reasons_are_not_identical(ablation):
    """Same stages, same rounds, same accepted -- and a different run."""
    full = _arm([["patcher no-op", "patcher no-op"]])
    off = _arm([["equivalence: benign divergence", "patcher no-op"]])
    keep = {"c0.sol"}
    assert not ablation.identical_to(off, full, keep), (
        "an arm that turned a refuted patch into a no-op was reported as identical")


def test_matching_rejection_reasons_still_are(ablation):
    """The check must stay able to say yes, or every null becomes a false positive."""
    full = _arm([["patcher no-op", "equivalence: benign divergence"]])
    off = _arm([["equivalence: benign divergence", "patcher no-op"]])
    keep = {"c0.sol"}
    assert ablation.identical_to(off, full, keep), (
        "the same reasons in a different order are not a difference worth reporting")


def test_the_report_consults_the_check_rather_than_the_verified_count(ablation):
    """The defect was not the key; it was that the note never called the function."""
    import inspect

    src = inspect.getsource(ablation.report)
    assert "identical_to(" in src, (
        "report() still decides 'changed nothing' from the verified count alone, so the "
        "claim it prints is stronger than anything it checked")
