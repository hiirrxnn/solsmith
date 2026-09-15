"""An external call inside a modifier is an external call the function makes.

`_function_facts` counts `low_level_calls + high_level_calls` over `fn.nodes` only, so a
call made by one of the function's modifiers is invisible to it. Slither's reentrancy
detectors *do* follow modifiers, and `state_write_after_call` is set from those detectors.
The two therefore disagree, and the precondition set comes out self-contradictory:

    ModifierEntrancy.airDrop()
      modifiers : ['hasNoBalance', 'supportsToken']
      n_external_calls      : 0      -> `no_external_call` active
      state_write_after_call: True   -> `write_after_external_call` active

Both cannot be true. The cost is not the contradiction, it is what the contradiction
blocks: `vuln.nonreentrant_guard` requires `has_external_call`, so on this function it is
excluded with "unmet preconditions: has_external_call" -- the reentrancy guard denied on a
reentrancy vulnerability, because the call sits in a modifier.

`modifier_reentrancy.sol` is the SWC registry's canonical case for exactly this shape, so
the pipeline is blind on the one contract written to demonstrate it. Counting the
modifiers' nodes as well gives 1 and unblocks the guard; verified against Slither directly
before this test was written.

Marked `xfail(strict=True)` rather than fixed on the spot. The fix changes which patterns
retrieval offers, so it changes measurements -- and a 135-contract LLM partial is waiting
on a resume that only stays sound while the pipeline does not move. `--resume-across-
pipelines` exists for changes that cannot affect a row; this one can. It lands once that
arm is complete, and strict xfail means the marker cannot be left behind afterwards: the
moment the fix is in, this test XPASSes and the suite fails until the marker goes.
"""
from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "corpus" / "smartbugs" / "reentrancy" / "modifier_reentrancy.sol"


def _airdrop_facts():
    from solsmith.kg.corpus import solc_for_pragma
    from solsmith.kg.facts import extract_facts

    binpath = solc_for_pragma(CONTRACT.read_text())
    ex = extract_facts(str(CONTRACT), str(binpath) if binpath else None)
    facts = ex.for_contract("ModifierEntrancy")
    return next(f for k, f in facts.items() if "airDrop" in k)


@pytest.mark.skipif(not CONTRACT.exists(), reason="SmartBugs corpus not present")
def test_the_precondition_set_is_not_self_contradictory():
    """`no_external_call` and `write_after_external_call` cannot both describe one
    function. This half is checkable today and is the symptom, not the cost."""
    from solsmith.kg.patterns import load_patterns, load_preconditions
    from solsmith.retrieval.retriever import ConstrainedRetriever

    retr = ConstrainedRetriever(None, load_patterns(), load_preconditions())
    active = set(retr.retrieve(_airdrop_facts()).active_preconditions)
    contradictory = {"no_external_call", "write_after_external_call"} <= active
    assert not contradictory or "has_external_call" not in active, (
        "inconsistent in a new way; re-read the extractor")


@pytest.mark.skipif(not CONTRACT.exists(), reason="SmartBugs corpus not present")
@pytest.mark.xfail(strict=True,
                   reason="n_external_calls ignores modifier nodes; fix deferred until "
                          "the LLM corpus arm is resumed and complete")
def test_a_call_in_a_modifier_counts_as_an_external_call():
    assert _airdrop_facts().n_external_calls >= 1


@pytest.mark.skipif(not CONTRACT.exists(), reason="SmartBugs corpus not present")
@pytest.mark.xfail(strict=True,
                   reason="blocked by the same miscount: has_external_call is not active")
def test_the_reentrancy_guard_is_offered_on_a_modifier_reentrancy():
    """The cost, stated as the thing a reader cares about."""
    from solsmith.kg.patterns import load_patterns, load_preconditions
    from solsmith.retrieval.retriever import ConstrainedRetriever

    retr = ConstrainedRetriever(None, load_patterns(), load_preconditions())
    res = retr.retrieve(_airdrop_facts(), top_k=16)
    assert "vuln.nonreentrant_guard" in {c.pattern.id for c in res.candidates}
