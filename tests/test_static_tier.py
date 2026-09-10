"""The static tier has to appear in the report it is documented as part of.

`equivalence.py` opens by describing three tiers, `Tier.T1_STATIC` exists, and
`strongest_conclusive` ranks it -- but nothing ever constructed a `TierResult` for it, so
no report could ever exhibit one. The check itself was not missing: `optimise` runs
`security_delta` and rejects the round when Slither reports a new finding. It just left no
trace, so a rejection by tier 1 and a round where nothing concluded were both `tier=None`,
and the tier that actually refuted the patch was unattributable.

Two rules decide the outcomes below.

**A clean Slither delta is INCONCLUSIVE, never HOLDS.** "No new high or medium finding"
is not a proof of behavioural equivalence, and marking it HOLDS would let
`strongest_conclusive` report T1 whenever T2 was inconclusive -- a static check credited
with establishing equivalence, which is the over-claim this project exists to refuse.
Keeping it INCONCLUSIVE also means `outcome.tier` still reports T2 or T3 exactly as
before, so no artefact moves.

**A regression is VIOLATED**, which is conclusive, so `strongest_conclusive` returns
T1_STATIC and `verified` is False -- the latter already held, since `verified` refuses
any report carrying a VIOLATED tier.
"""
from __future__ import annotations

from solsmith.kg.schema import EquivalenceMode
from solsmith.verify.equivalence import (
    EquivalenceReport,
    Outcome,
    Tier,
    TierResult,
    static_tier,
)


def _clean():
    class _D:
        has_regression = False

        @staticmethod
        def summary():
            return "no new findings"
    return _D()


def _regressed():
    class _D:
        has_regression = True

        @staticmethod
        def summary():
            return "+1 reentrancy-eth"
    return _D()


def test_a_clean_delta_is_recorded_but_concludes_nothing():
    t = static_tier(_clean())
    assert t.tier is Tier.T1_STATIC
    assert t.outcome is Outcome.INCONCLUSIVE, (
        "a clean Slither delta would then count as established equivalence")


def test_a_regression_is_a_refutation_at_tier_one():
    t = static_tier(_regressed())
    assert t.tier is Tier.T1_STATIC and t.outcome is Outcome.VIOLATED
    assert "reentrancy-eth" in t.detail, "the finding that refuted it must be readable"


def test_a_refuting_static_tier_is_the_strongest_conclusion():
    r = EquivalenceReport(mode=EquivalenceMode.STRICT)
    r.tiers.append(static_tier(_regressed()))
    assert r.strongest_conclusive is Tier.T1_STATIC
    assert not r.verified


def test_a_clean_static_tier_does_not_displace_the_fuzzer():
    """The regression that would have shown up in every artefact: `outcome.tier` must
    still say T2_FUZZ on an ordinary verified round."""
    r = EquivalenceReport(mode=EquivalenceMode.STRICT)
    r.tiers.append(static_tier(_clean()))
    r.tiers.append(TierResult(Tier.T2_FUZZ, Outcome.HOLDS))
    r.benign_equivalent = True
    assert r.strongest_conclusive is Tier.T2_FUZZ
    assert r.verified


def test_a_clean_static_tier_alone_concludes_nothing():
    r = EquivalenceReport(mode=EquivalenceMode.STRICT)
    r.tiers.append(static_tier(_clean()))
    assert r.strongest_conclusive is None
