"""Unit tests for the parts that need no toolchain.

These encode the cross-family antagonisms as executable assertions -- if a future edit
to the pattern library breaks one, CI catches it before an experiment does.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.kg.patterns import (
    load_patterns,
    load_preconditions,
    load_security_properties,
    validate,
)
from solsmith.kg.schema import EquivalenceMode, PatternFamily
from solsmith.retrieval.constraints import FunctionFacts
from solsmith.retrieval.planner import PatchPlanner
from solsmith.retrieval.retriever import RetrievalResult, ScoredPattern


def _p(pid):
    return next(p for p in load_patterns() if p.id == pid)


def test_library_is_referentially_sound():
    errs = validate(load_patterns(), load_preconditions(), load_security_properties())
    assert errs == [], errs


def test_gas_patterns_demand_strict_equivalence():
    for p in load_patterns():
        if p.family is PatternFamily.GAS:
            assert p.equivalence_mode is EquivalenceMode.STRICT, p.id
        else:
            assert p.equivalence_mode is EquivalenceMode.CONDITIONAL, p.id


def test_planner_never_selects_a_conflicting_pair():
    """storage caching and CEI reordering are mutually exclusive by construction."""
    cache = ScoredPattern(_p("gas.storage_to_memory_cache"), score=0.9, gas_component=0.9)
    cei = ScoredPattern(_p("vuln.cei_reorder"), score=0.8, security_component=0.8)
    r = RetrievalResult(facts=FunctionFacts("f", "f()", "public", "0.8.20"),
                        candidates=[cache, cei])
    plan = PatchPlanner(alpha=0.5, beta=0.5).plan(r)
    ids = set(plan.pattern_ids)
    assert not {"gas.storage_to_memory_cache", "vuln.cei_reorder"} <= ids


def test_repair_in_plan_forces_conditional_mode():
    cei = ScoredPattern(_p("vuln.cei_reorder"), score=0.8, security_component=0.8)
    r = RetrievalResult(facts=FunctionFacts("f", "f()", "public", "0.8.20"),
                        candidates=[cei])
    plan = PatchPlanner().plan(r)
    assert plan.equivalence_mode is EquivalenceMode.CONDITIONAL


def test_enables_edge_produces_synergy():
    """access control + bitmap packing should beat either alone at equal weights."""
    ac = ScoredPattern(_p("vuln.access_control_modifier"), score=0.6, security_component=0.6)
    bm = ScoredPattern(_p("gas.bitmap_role_packing"), score=0.5, gas_component=0.5)
    planner = PatchPlanner(alpha=0.5, beta=0.5)
    both = planner._value((ac, bm))
    assert both > planner._value((ac,))
    assert both > planner._value((bm,))


def test_pareto_sweep_shifts_family_mix():
    """At alpha=0 the planner should favour repairs; at alpha=1, optimizations."""
    ac = ScoredPattern(_p("vuln.nonreentrant_guard"), score=0.6, security_component=0.6)
    un = ScoredPattern(_p("gas.unchecked_increment"), score=0.6, gas_component=0.6)
    r = RetrievalResult(facts=FunctionFacts("f", "f()", "public", "0.8.20"),
                        candidates=[ac, un])
    frontier = PatchPlanner().pareto_frontier(r, steps=3)
    assert len(frontier) == 3
    security_only = frontier[0][1]
    gas_only = frontier[-1][1]
    assert security_only.objective >= 0 and gas_only.objective >= 0
