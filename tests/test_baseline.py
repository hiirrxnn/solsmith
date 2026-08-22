"""RQ2 machinery: safety edges, and the arms of the sequential baseline.

The experiment these support is the decisive one in docs/EXPERIMENTS.md -- if sequential
composition of a gas pass and a repair pass were lossless, the joint formulation would
have no subject. These tests pin the mechanism, not the measured outcome.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.kg.patterns import load_patterns, load_preconditions
from solsmith.kg.schema import PatternFamily
from solsmith.retrieval.constraints import FunctionFacts
from solsmith.retrieval.retriever import ConstrainedRetriever


def _retriever(safety_edges: bool) -> ConstrainedRetriever:
    return ConstrainedRetriever(None, load_patterns(), load_preconditions(),
                                safety_edges=safety_edges)


def _reentrancy_safe_reader() -> FunctionFacts:
    """A function that repeatedly reads state, makes an external call, and currently
    holds `reentrancy_safe` -- the exact shape where caching is unsafe."""
    f = FunctionFacts("f", "claim()", "external", "0.8.20")
    f.repeated_state_reads = {"totalStaked": 3}
    f.n_external_calls = 1
    f.holds_properties = {"reentrancy_safe", "cei_compliant"}
    return f


def test_safety_edges_exclude_caching_when_the_property_is_held():
    res = _retriever(True).retrieve(_reentrancy_safe_reader())
    assert "gas.storage_to_memory_cache" in res.excluded
    assert "endanger" in res.excluded["gas.storage_to_memory_cache"]


def test_disabling_safety_edges_lets_the_unsafe_rewrite_through():
    """The `no_safety_edges` ablation, and what the sequential baseline reproduces:
    neither GasAgent nor SCPatcher has a cross-family tension edge at all."""
    res = _retriever(False).retrieve(_reentrancy_safe_reader())
    assert "gas.storage_to_memory_cache" not in res.excluded
    assert any(c.pattern.id == "gas.storage_to_memory_cache" for c in res.candidates)


def test_safety_edges_are_asymmetric_in_time():
    """The subtle failure the guarded arms expose: you can only violate a property the
    function *already holds*. Before the repair runs there is nothing to protect, so
    safety exclusion cannot save a gas-first pipeline."""
    unrepaired = _reentrancy_safe_reader()
    unrepaired.holds_properties = set()          # still vulnerable, repair not yet applied
    unrepaired.state_write_after_call = True
    res = _retriever(True).retrieve(unrepaired)
    assert "gas.storage_to_memory_cache" not in res.excluded


def test_safety_edges_default_to_on():
    assert ConstrainedRetriever(None, [], []).safety_edges is True


def test_conflict_edge_is_order_independent():
    """CONFLICTS_WITH is what makes the joint arm correct in both orders, because unlike
    MAY_VIOLATE it does not depend on which patch has already been applied."""
    cei = next(p for p in load_patterns() if p.id == "vuln.cei_reorder")
    assert "gas.storage_to_memory_cache" in cei.conflicts_with


def test_every_arm_names_a_family_order_and_a_safety_setting():
    from scripts.run_baseline import ARMS

    assert ARMS["joint"] == (None, True)
    for arm, (families, safety) in ARMS.items():
        assert isinstance(safety, bool)
        if families is not None:
            assert set(families) == {PatternFamily.GAS, PatternFamily.VULN}
            assert len(families) == 2, arm


def test_sequential_arms_come_in_guarded_and_unguarded_pairs():
    from scripts.run_baseline import ARMS

    sequential = {a for a in ARMS if a != "joint"}
    assert {"gas_first", "vuln_first"} <= sequential
    assert {"gas_first_guarded", "vuln_first_guarded"} <= sequential
    assert ARMS["gas_first"][1] is False and ARMS["gas_first_guarded"][1] is True
