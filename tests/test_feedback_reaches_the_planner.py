"""The contextual failure penalty must change what the planner selects.

Found by an ablation returning a null, which is what ablations are for. `no_feedback`
against `full` over two graph-warmed passes on the reentrancy class came back identical --
28 planned, 55 attempts, 22 verified in both -- with the mechanism demonstrably live: the
full arm accumulated 12 `FAILED_IN` edges carrying 183 recorded failures, and
`failure_penalty` returns 1/(1+n) for them.

The reason was one field. `failure_penalty` was multiplied into `ScoredPattern.score`, and
`PatchPlanner._value` -- the MWIS objective that actually selects the plan -- sums
`gas_component` and `security_component` and never reads `score`. So `.score` reached only
`_greedy` (the `no_planner` arm's fallback), `_beam` (above 14 candidates), and the number
printed in the LLM prompt. On the full system with an exact search, the contextual
blacklist could not move a plan at all.

Two wrong explanations were checked and discarded before this one, both by measurement.
"The planner has only one candidate to choose from": 94% of rounds on this class have two
or more. "The planner selects every candidate anyway": it selects a strict subset in 94%
of rounds. Both would have been comfortable stories; neither survived counting.

This matters more than an ordinary wiring bug because contextual -- rather than flat,
global -- blacklisting is the specific advance this project claims over GasAgent.
"""
from __future__ import annotations

from solsmith.kg.patterns import load_patterns
from solsmith.retrieval.planner import PatchPlanner
from solsmith.retrieval.retriever import ScoredPattern

PATTERNS = {p.id: p for p in load_patterns()}
CEI = PATTERNS["vuln.cei_reorder"]
GUARD = PATTERNS["vuln.nonreentrant_guard"]


def _sp(pattern, security=0.9, penalty=1.0):
    return ScoredPattern(pattern, security * penalty, security_component=security,
                         penalty=penalty)


def test_a_penalised_pattern_is_worth_less_to_the_planner():
    p = PatchPlanner()
    clean = p._value((_sp(CEI),))
    punished = p._value((_sp(CEI, penalty=0.05),))
    assert punished < clean, "the penalty never reached the objective"


def test_the_penalty_scales_the_contribution():
    """1/(1+n) is the shape `failure_penalty` returns, so two failures is a third."""
    p = PatchPlanner()
    assert p._value((_sp(CEI, penalty=1 / 3),)) == p._value((_sp(CEI),)) / 3


def test_an_unpenalised_pattern_is_unchanged():
    """The default has to stay exactly what it was, or every plan shifts on a fix that
    was meant to change only penalised ones."""
    p = PatchPlanner()
    assert p._value((_sp(CEI),)) == p.alpha * 0.0 + p.beta * 0.9


def test_a_heavily_penalised_pattern_loses_to_a_clean_one():
    """The behaviour the mechanism exists for: a pattern that keeps failing in this
    structural context stops being selected over one that has not."""
    p = PatchPlanner()
    punished = p._value((_sp(CEI, security=0.9, penalty=0.05),))
    clean = p._value((_sp(GUARD, security=0.5),))
    assert clean > punished, (
        "a pattern with 19 recorded failures here still outranks an unblemished one")


def test_the_components_stay_unpenalised_for_reporting():
    """`gas_component` and `security_component` are what the tables report and what
    evidence means; discounting them in place would make a measurement look smaller
    because of an unrelated failure elsewhere."""
    sp = _sp(CEI, security=0.9, penalty=0.05)
    assert sp.security_component == 0.9
    assert sp.score == 0.9 * 0.05
    assert sp.penalty == 0.05


def test_the_default_penalty_is_one():
    """Every construction site that does not know about penalties must be neutral."""
    assert ScoredPattern(CEI, 0.4).penalty == 1.0
