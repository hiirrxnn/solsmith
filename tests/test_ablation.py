"""RQ4 ablation arms: does each switch actually disable the mechanism it names?

An ablation that silently changes nothing is worse than no ablation, because the
resulting table -- seven arms, identical columns -- reads as "no component matters" and
is unfalsifiable. So every test here names a *specific* pattern that must appear or must
not, on a candidate set built to contain the mechanism under test. Asserting that the arm
returns a list, or that two arms differ somewhere, would pass against a switch wired to
nothing.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.eval.ablation import ABLATIONS, Ablation
from solsmith.eval.ablation import get as get_ablation
from solsmith.kg.patterns import load_patterns, load_preconditions
from solsmith.kg.schema import EquivalenceMode
from solsmith.optimise import RoundOutcome, _record_failure
from solsmith.retrieval.constraints import FunctionFacts
from solsmith.retrieval.planner import PatchPlanner
from solsmith.retrieval.retriever import (
    ConstrainedRetriever,
    RetrievalResult,
    ScoredPattern,
)
from solsmith.verify.equivalence import (
    EquivalenceReport,
    Outcome,
    Tier,
    TierResult,
)

CACHE = "gas.storage_to_memory_cache"
CEI = "vuln.cei_reorder"


def _p(pid):
    return next(p for p in load_patterns() if p.id == pid)


def _conflicting_candidates() -> RetrievalResult:
    """The antagonistic pair from RQ2: caching a read the repair is about to invalidate."""
    return RetrievalResult(
        facts=FunctionFacts("f", "f()", "public", "0.8.20"),
        candidates=[ScoredPattern(_p(CACHE), score=0.9, gas_component=0.9),
                    ScoredPattern(_p(CEI), score=0.8, security_component=0.8)],
    )


# ------------------------------------------------------------------ registry

def test_every_arm_disables_exactly_one_mechanism():
    """`full` disables nothing; every other arm turns off one switch and only one.

    Two switches in one arm would make the resulting difference unattributable, which is
    the entire failure mode an ablation exists to avoid.
    """
    assert ABLATIONS["full"].disabled == "(nothing)"
    for name, ab in ABLATIONS.items():
        if name == "full":
            continue
        assert len(ab.disabled.split(", ")) == 1, f"{name} disables {ab.disabled}"


# Which switch each arm is supposed to move. Written out rather than derived from the
# name, because `no_code_rag` deliberately does not disable "the KG" -- the pattern layer
# is the graph and every arm keeps it -- and a name-based check would either force a
# misleading rename or quietly accept an arm wired to the wrong flag.
ARM_SWITCH = {
    "no_code_rag": "code_rag",
    "no_exemplar_properties": "exemplar_properties",
    "no_constraints": "constraints",
    "no_safety_edges": "safety_edges",
    "no_planner": "planner",
    "no_outer_loop": "outer_loop",
    "no_symbolic": "symbolic",
    "no_feedback": "feedback",
}


def test_every_arm_is_wired_to_the_switch_it_claims():
    assert set(ARM_SWITCH) | {"full"} == set(ABLATIONS)
    for name, field in ARM_SWITCH.items():
        assert ABLATIONS[name].disabled == field, name


def test_a_typo_raises_rather_than_falling_back_to_full():
    """A silent fallback would print the full system's column under an ablation's name."""
    with pytest.raises(KeyError, match="unknown ablation"):
        get_ablation("no_planer")


def test_only_the_acceptance_arms_are_marked_incomparable():
    """`verified` means a weaker thing under these two, and the runner must know it."""
    weak = {n for n, ab in ABLATIONS.items() if ab.weakens_acceptance}
    assert weak == {"no_outer_loop", "no_symbolic"}


# ------------------------------------------------------------------ no_planner

def test_no_planner_selects_the_pair_the_full_planner_refuses():
    """The mechanism, not a proxy for it.

    `gas.storage_to_memory_cache` and `vuln.cei_reorder` are joined by CONFLICTS_WITH,
    and RQ2 shows that applying both ships a contract every detector calls repaired and
    whose author's tests fail. The full planner must drop one; the ablated planner must
    select both, or it is not reproducing what prior work does.
    """
    r = _conflicting_candidates()

    full = PatchPlanner(alpha=0.5, beta=0.5).plan(r)
    assert not {CACHE, CEI} <= set(full.pattern_ids)

    ablated = PatchPlanner(alpha=0.5, beta=0.5, conflict_aware=False).plan(r)
    assert {CACHE, CEI} <= set(ablated.pattern_ids)


def test_no_planner_records_the_conflict_it_ignored():
    """The arm reports the mechanism firing, so the finding is not inferred from a funnel."""
    ablated = PatchPlanner(conflict_aware=False).plan(_conflicting_candidates())
    notes = [n for n in ablated.notes if n.startswith("CONFLICT IGNORED")]
    assert notes, ablated.notes
    assert CEI in notes[0] or CACHE in notes[0]


def test_greedy_still_declines_a_pattern_that_lowers_the_objective():
    """`no_planner` drops the independence constraint, not the objective.

    Taking everything regardless of value would make the arm a straw man: prior work
    ranks candidates and applies the good ones, it does not apply patterns it scores as
    harmful.
    """
    good = ScoredPattern(_p(CEI), score=0.8, security_component=0.8)
    harmful = ScoredPattern(_p(CACHE), score=-0.5, gas_component=-0.5)
    r = RetrievalResult(facts=FunctionFacts("f", "f()", "public", "0.8.20"),
                        candidates=[good, harmful])
    plan = PatchPlanner(alpha=0.5, beta=0.5, conflict_aware=False).plan(r)
    assert plan.pattern_ids == [CEI]


# ------------------------------------------------------------------ no_constraints

def _retriever(**kw) -> ConstrainedRetriever:
    return ConstrainedRetriever(None, load_patterns(), load_preconditions(), **kw)


def test_no_constraints_proposes_a_pattern_whose_preconditions_are_unmet():
    """A function with no external call cannot host a CEI reorder, and says so.

    The full retriever excludes it at S1. The ablated one must propose it anyway --
    that is what similarity-only retrieval does, and the exclusion reason must still be
    recorded so the arm can name what it proposed rather than only count it.
    """
    facts = FunctionFacts("f", "f()", "public", "0.8.20")   # no calls, no state writes

    full = _retriever().retrieve(facts)
    assert CEI not in {c.pattern.id for c in full.candidates}
    assert CEI in full.excluded

    ablated = _retriever(constraints=False).retrieve(facts)
    assert CEI in {c.pattern.id for c in ablated.candidates}
    assert CEI in ablated.excluded, "the reason must survive so the arm can report it"


def test_constraints_switch_leaves_the_safety_stage_alone():
    """One switch, one mechanism: S2 must keep excluding when only S1 is off."""
    facts = FunctionFacts("f", "f()", "public", "0.8.20")
    ablated = _retriever(constraints=False).retrieve(facts)
    reasons = " ".join(ablated.excluded.values())
    assert "unmet preconditions" in reasons


# ------------------------------------------------------------------ no_feedback

class _RecordingStore:
    def __init__(self):
        self.calls: list[tuple] = []

    def record_failure(self, pattern_id, precondition_id, reason):
        self.calls.append((pattern_id, precondition_id, reason))


def test_rejected_rounds_write_failure_edges():
    """The corpus pipeline learned from success only; this is the other direction.

    `feed_evidence` ran on every accepted round while `record_failure` was reachable
    from the LangGraph loop alone, which no experiment drives -- so the contextual
    blacklist could not fire during any measured run.
    """
    store = _RecordingStore()
    r = RetrievalResult(facts=FunctionFacts("f", "f()", "public", "0.8.20"))
    r.active_preconditions = {"pre.z_last", "pre.a_first"}

    _record_failure(store, ABLATIONS["full"], [CEI], r, "equivalence: exploit not closed")

    assert store.calls == [(CEI, "pre.a_first", "equivalence: exploit not closed")]


def test_no_feedback_writes_nothing():
    store = _RecordingStore()
    r = RetrievalResult(facts=FunctionFacts("f", "f()", "public", "0.8.20"))
    r.active_preconditions = {"pre.a_first"}
    _record_failure(store, ABLATIONS["no_feedback"], [CEI], r, "rejected")
    assert store.calls == []


def test_no_store_is_not_an_error():
    """Analysis and the deterministic arm both run without a database."""
    r = RetrievalResult(facts=FunctionFacts("f", "f()", "public", "0.8.20"))
    r.active_preconditions = {"pre.a_first"}
    _record_failure(None, ABLATIONS["full"], [CEI], r, "rejected")


# ------------------------------------------------------------------ counterfactual

def test_unsound_means_accepted_here_and_refuted_by_the_full_oracle():
    assert RoundOutcome("f", [CEI], "CONDITIONAL", accepted=True,
                        oracle_verdict="refuted").unsound
    assert not RoundOutcome("f", [CEI], "CONDITIONAL", accepted=True,
                            oracle_verdict="upheld").unsound
    # A rejected round cannot ship anything, and a round that never reached the verifier
    # is not evidence in either direction.
    assert not RoundOutcome("f", [CEI], "CONDITIONAL", accepted=True).unsound
    assert not RoundOutcome("f", [CEI], "CONDITIONAL", accepted=False,
                            oracle_verdict="refuted").unsound


def test_an_undecided_round_is_not_counted_as_a_refutation():
    """The distinction that cost this project 22 misfiled rounds once already.

    A harness that will not compile and a patch that demonstrably breaks honest
    behaviour are both "not verified". Only the second is a finding, and folding the
    first into `no_outer_loop`'s headline would let infrastructure failure inflate it.
    """
    undecided = RoundOutcome("f", [CEI], "CONDITIONAL", accepted=True,
                             oracle_verdict="undecided")
    assert not undecided.unsound


# ------------------------------------------------------------------ oracle verdict

def _report(**kw) -> EquivalenceReport:
    r = EquivalenceReport(mode=kw.pop("mode", EquivalenceMode.CONDITIONAL))
    for k, v in kw.items():
        setattr(r, k, v)
    return r


def test_a_harness_that_concluded_nothing_is_undecided_not_refuted():
    r = _report(tiers=[TierResult(Tier.T2_FUZZ, Outcome.INCONCLUSIVE,
                                  detail="harness did not compile")])
    assert r.verified is False
    assert r.verdict == "undecided"


def test_one_blind_actor_does_not_unverify_what_another_proved():
    """A multi-actor harness routinely has both flags set on one round.

    `adversarial_blind` means *some* actor could not reach the bug;
    `adversarial_divergent` means *some* actor demonstrated it closed. When both hold
    the relation was established, and reading blindness first reported 22 of the
    reentrancy class's verified repairs as undecided.
    """
    r = _report(tiers=[TierResult(Tier.T2_FUZZ, Outcome.HOLDS)],
                benign_equivalent=True, adversarial_divergent=True,
                adversarial_blind=True)
    assert r.verified is True
    assert r.verdict == "upheld"


def test_a_blind_actor_leaves_the_repair_undecided():
    """No actor could rob the original, so nothing was learned about the patch."""
    r = _report(tiers=[TierResult(Tier.T2_FUZZ, Outcome.HOLDS)],
                benign_equivalent=True, adversarial_divergent=False,
                adversarial_blind=True)
    assert r.verdict == "undecided"


def test_a_vacuous_repair_is_refuted():
    """An actor robbed the original and the patch did not stop it."""
    r = _report(tiers=[TierResult(Tier.T2_FUZZ, Outcome.HOLDS)],
                benign_equivalent=True, adversarial_divergent=False,
                adversarial_blind=False)
    assert r.verdict == "refuted"


def test_benign_divergence_is_refuted():
    r = _report(tiers=[TierResult(Tier.T2_FUZZ, Outcome.VIOLATED,
                                  detail="benign-domain divergence")])
    assert r.verdict == "refuted"


def test_a_real_repair_is_upheld():
    r = _report(tiers=[TierResult(Tier.T2_FUZZ, Outcome.HOLDS)],
                benign_equivalent=True, adversarial_divergent=True)
    assert r.verified is True
    assert r.verdict == "upheld"


def test_full_arm_is_the_default_everywhere():
    """`optimise()` must not require an ablation argument to behave as the full system."""
    from solsmith.optimise import FULL
    assert FULL is ABLATIONS["full"]
    assert isinstance(FULL, Ablation)


# ------------------------------------------------------------------ frontier

def test_the_frontier_carries_the_planner_configuration_into_its_sub_planners():
    """A sweep must measure the arm it was asked for, not the full system under its name.

    `pareto_frontier` builds one sub-planner per weighting. It passed `gamma` and not
    `conflict_aware`, so a planner configured for `no_planner` handed back a frontier
    computed by conflict-*aware* planners -- the ablation silently undone, and the
    carried `gamma` is what made the omission look complete.
    """
    r = _conflicting_candidates()
    ablated = PatchPlanner(conflict_aware=False)
    for _alpha, plan in ablated.pareto_frontier(r, steps=3):
        if len(plan.pattern_ids) > 1:
            assert {CACHE, CEI} <= set(plan.pattern_ids)
            break
    else:
        raise AssertionError("no weighting selected both patterns; the arm did not apply")

    for _alpha, plan in PatchPlanner().pareto_frontier(r, steps=3):
        assert not {CACHE, CEI} <= set(plan.pattern_ids)


def test_a_single_step_frontier_does_not_divide_by_zero():
    """`--steps 1` is reachable from the CLI."""
    plans = PatchPlanner(alpha=0.7).pareto_frontier(_conflicting_candidates(), steps=1)
    assert len(plans) == 1
    assert plans[0][0] == 0.7


def test_a_rejection_is_charged_to_the_patterns_the_patcher_applied():
    """Not to every planned pattern: one the patcher never applied learned nothing."""
    from solsmith.optimise import _attribution

    plan = ["vuln.cei_reorder", "vuln.access_control_modifier"]
    assert _attribution(plan, ["vuln.cei_reorder"]) == ["vuln.cei_reorder"]
    # A patcher that cannot say what it applied is charged for the whole plan.
    assert _attribution(plan, []) == plan
    assert _attribution(plan, None) == plan


def test_a_rejected_mixed_round_is_followed_by_its_gas_rewrites_alone():
    """The cache rode in rounds with an undecided overflow guard and died with them."""
    from types import SimpleNamespace

    from solsmith.kg.schema import EquivalenceMode, PatternFamily
    from solsmith.optimise import _gas_only
    from solsmith.retrieval.planner import Plan

    def sp(pid, fam):
        return SimpleNamespace(pattern=SimpleNamespace(id=pid, family=fam))

    gas = sp("gas.storage_to_memory_cache", PatternFamily.GAS)
    vuln = sp("vuln.explicit_overflow_check", PatternFamily.VULN)
    mixed = Plan(patches=[vuln, gas], equivalence_mode=EquivalenceMode.CONDITIONAL)

    follow = _gas_only(mixed, "equivalence not established: mode=CONDITIONAL ...")
    assert [p.pattern.id for p in follow.patches] == ["gas.storage_to_memory_cache"]
    assert follow.equivalence_mode is EquivalenceMode.STRICT
    assert "gas-only follow-up" in follow.notes
    assert mixed.equivalence_mode is EquivalenceMode.CONDITIONAL     # original untouched

    # Not after a verdict that says nothing about which half failed, and not for a plan
    # with nothing to split.
    assert _gas_only(mixed, "patched contract does not compile: ...") is None
    assert _gas_only(Plan(patches=[vuln]), "equivalence not established") is None
    assert _gas_only(Plan(patches=[gas]), "equivalence not established") is None
    # A gas rewrite that did not apply in the mixed round will not apply alone.
    assert _gas_only(mixed, "equivalence not established",
                     ["vuln.explicit_overflow_check"]) is None
    assert _gas_only(mixed, "equivalence not established",
                     ["vuln.explicit_overflow_check", "gas.storage_to_memory_cache"])


def test_a_follow_up_is_never_followed_up():
    import inspect

    from solsmith import optimise

    src = inspect.getsource(optimise.optimise)
    assert "if forced is None and not outcome.accepted:" in src


def test_a_lockout_is_followed_by_the_plan_without_the_owner_check():
    from types import SimpleNamespace

    from solsmith.kg.schema import PatternFamily
    from solsmith.optimise import _without_owner_check
    from solsmith.retrieval.planner import Plan

    def patch(pid, family=PatternFamily.VULN):
        return SimpleNamespace(pattern=SimpleNamespace(id=pid, family=family))

    check, memory = patch("vuln.access_control_modifier"), patch("vuln.memory_for_local")
    plan = Plan(patches=[check, memory])
    locked = "equivalence not established: mode=CONDITIONAL benign_equiv=False locked_out=True"
    follow = _without_owner_check(plan, locked, ["vuln.access_control_modifier"])
    assert [p.pattern.id for p in follow.patches] == ["vuln.memory_for_local"]
    assert "without the owner check" in follow.notes
    # Any other refusal, a check that was never applied, or nothing left: no follow-up.
    assert _without_owner_check(plan, "equivalence not established: benign_equiv=False") is None
    assert _without_owner_check(plan, locked, ["vuln.memory_for_local"]) is None
    assert _without_owner_check(Plan(patches=[check]), locked) is None
    assert _without_owner_check(Plan(patches=[memory]), locked) is None

