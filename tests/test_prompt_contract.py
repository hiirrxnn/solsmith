"""The prompt is a seam, and it is the one seam nothing tested.

`agents/prompts.py` was the only module in the package no test referenced. It is also
where the system's contributions have to actually reach the model: a plan the graph
produced, the facts static analysis established, the security properties retrieval
protected, and the corpus exemplars that make this KG-RAG rather than plain prompting.

`str.format` fails asymmetrically, and only one direction is loud. Renaming a placeholder
in the template raises `KeyError` at the call site -- but *removing* one is silent: the
call still succeeds and that half of the system simply never reaches the model. That is
not hypothetical. `PatcherAgent.apply`'s own docstring records it happening: "the graph
half of the system was built before this parameter existed and fed nothing, so the model
saw a plan and a contract but never the corpus evidence behind them."

These tests format the real templates with the real producers' output -- a `Reference`
through `render_references`, a `Plan` of `ScoredPattern`s, a `FunctionFacts` -- and assert
the content arrives. Asserting the template merely contains `{kg_references}` would pass
against a call site that passes an empty string.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.agents import prompts
from solsmith.kg.corpus import FunctionDoc
from solsmith.kg.patterns import load_patterns
from solsmith.kg.schema import EquivalenceMode
from solsmith.retrieval.constraints import FunctionFacts
from solsmith.retrieval.planner import Plan
from solsmith.retrieval.rag import Reference, render_references
from solsmith.retrieval.retriever import ScoredPattern

MARKER = "uint256 cachedTotal = totalStaked;"


def _reference() -> Reference:
    doc = FunctionDoc(
        id="OpenZeppelin/Staking.sol:Staking.claim()",
        file="Staking.sol", contract="Staking", name="claim",
        signature="claim()", visibility="public",
        source=f"function claim() public {{ {MARKER} }}",
    )
    return Reference(doc=doc, s_sem=0.11, s_final=0.09, trust="High")


def _plan() -> Plan:
    p = next(x for x in load_patterns() if x.id == "vuln.cei_reorder")
    plan = Plan(patches=[ScoredPattern(p, score=0.81, security_component=0.81)],
                objective=0.81)
    plan.equivalence_mode = EquivalenceMode.CONDITIONAL
    return plan


def _facts() -> FunctionFacts:
    f = FunctionFacts("Staking.claim", "Staking.claim()", "public", "0.8.20")
    f.n_external_calls = 1
    f.state_write_after_call = True
    return f


def _render() -> str:
    plan, facts = _plan(), _facts()
    plan_block = "\n".join(
        prompts.PLAN_ENTRY.format(
            pid=sp.pattern.id, family=sp.pattern.family.value, score=sp.score,
            name=sp.pattern.name, description=sp.pattern.description,
            hint=sp.pattern.rewrite_hint or "-")
        for sp in plan.patches)
    facts_block = "\n".join(
        f"- {k}: {v}" for k, v in facts.__dict__.items()
        if k not in ("fid", "holds_properties")
        and v not in (None, [], {}, 0, False, ""))
    return prompts.PATCHER_USER.format(
        contract="Staking", signature=facts.signature, solc=facts.solc_version,
        objective=plan.objective, mode=plan.equivalence_mode.value,
        plan_block=plan_block, facts_block=facts_block,
        kg_references=render_references([_reference()]),
        properties_block="prop.checks_effects_interactions",
        source="contract Staking { }")


# ------------------------------------------------------------------ content arrives

def test_the_retrieved_exemplar_reaches_the_prompt():
    """The failure that already happened once: the RAG half feeding nothing."""
    assert MARKER in _render()


def test_the_plan_reaches_the_prompt_with_its_pattern_id():
    out = _render()
    assert "vuln.cei_reorder" in out
    assert "CONDITIONAL" in out


def test_the_static_analysis_facts_reach_the_prompt():
    assert "state_write_after_call" in _render()


def test_the_protected_properties_reach_the_prompt():
    """Retrieval excluded anything endangering these; the model is told not to undo it."""
    assert "prop.checks_effects_interactions" in _render()


def test_nothing_is_left_unsubstituted():
    """A stray `{placeholder}` in the rendered text is a template the call site outgrew."""
    import re
    out = _render()
    leftovers = re.findall(r"\{[a-z_]+\}", out)
    assert not leftovers, leftovers


# ------------------------------------------------------------------ template contract

@pytest.mark.parametrize("field", [
    "contract", "signature", "solc", "objective", "mode", "plan_block",
    "facts_block", "kg_references", "properties_block", "source",
])
def test_the_patcher_template_still_declares_every_field_the_call_site_passes(field):
    """Removing a placeholder is the silent direction of a `str.format` mismatch.

    The call site keeps working and that argument goes nowhere, which is exactly how the
    knowledge-graph references came to be absent from every prompt.
    """
    assert "{" + field in prompts.PATCHER_USER


@pytest.mark.parametrize("field", ["category", "detail", "previous", "source",
                                   "counterexample_block"])
def test_the_refiner_template_still_declares_every_field(field):
    assert "{" + field in prompts.REFINER_USER


def test_the_refiner_names_every_rejection_category_the_loop_can_raise():
    """A category with no guidance gets a generic retry, which is what it was before."""
    from solsmith.agents.graph import Reject

    for r in Reject:
        assert r.value in prompts.REFINER_SYSTEM, r.value


def test_the_counterexample_block_is_optional_and_renders_empty():
    out = prompts.REFINER_USER.format(
        category="EQUIVALENCE", detail="benign divergence", previous="x", source="y",
        counterexample_block="")
    assert "## Rejection: EQUIVALENCE" in out
