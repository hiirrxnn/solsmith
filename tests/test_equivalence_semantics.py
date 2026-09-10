"""The distinction that motivates the whole project, as assertions."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.kg.schema import EquivalenceMode
from solsmith.verify.equivalence import (
    ComparisonPolicy,
    EquivalenceReport,
    Outcome,
    Tier,
    TierResult,
)


def _report(mode, benign, adversarial=None):
    r = EquivalenceReport(mode=mode)
    r.tiers.append(TierResult(Tier.T2_FUZZ, Outcome.HOLDS))
    r.benign_equivalent = benign
    r.adversarial_divergent = adversarial
    return r


def test_strict_mode_needs_only_benign_equivalence():
    assert _report(EquivalenceMode.STRICT, True).verified


def test_optimization_that_changes_behaviour_fails():
    assert not _report(EquivalenceMode.STRICT, False).verified


def test_vacuous_repair_is_rejected():
    """A 'fix' that leaves the exploit path intact passes every check prior work runs,
    and must fail ours."""
    assert not _report(EquivalenceMode.CONDITIONAL, True, adversarial=False).verified


def test_real_repair_is_accepted():
    assert _report(EquivalenceMode.CONDITIONAL, True, adversarial=True).verified


def test_repair_with_collateral_damage_is_rejected():
    assert not _report(EquivalenceMode.CONDITIONAL, False, adversarial=True).verified


def test_custom_errors_relaxes_revert_data_comparison_only():
    p = ComparisonPolicy.for_plan(["gas.custom_errors"])
    assert p.compare_revert_data is False
    assert p.compare_revert_status is True
    assert p.compare_storage is True


def test_default_policy_compares_everything_but_gas():
    p = ComparisonPolicy.for_plan(["gas.unchecked_increment"])
    assert p.compare_revert_data and p.compare_storage and p.compare_events
    assert p.compare_returndata and p.compare_revert_status
    # No `ignore_gas`: it could only ever be True -- gas differing between the two
    # contracts is the point of the project and this oracle never compares it -- so it
    # was documentation wearing a field's clothes. See ComparisonPolicy's docstring.
    assert not hasattr(p, "ignore_gas")
