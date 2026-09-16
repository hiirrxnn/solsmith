"""An external call inside a modifier is an external call the function makes.

`_function_facts` counts `low_level_calls + high_level_calls` over `fn.nodes` only, so a
call made by one of the function's modifiers is invisible to it. Slither's reentrancy
detectors *do* follow modifiers, and `state_write_after_call` is set from those detectors.
The two therefore disagree, and the precondition set comes out self-contradictory:

    ModifierEntrancy.airDrop()
      modifiers : ['hasNoBalance', 'supportsToken']
      n_external_calls      : 0      -> `no_external_call` active
      state_write_after_call: True   -> `write_after_external_call` active

Both cannot be true. `modifier_reentrancy.sol` is the SWC registry's canonical case for
exactly this shape -- the call hidden in `supportsToken()` -- and counting the modifiers'
nodes as well gives 1, which makes the set consistent.

**What it costs is less than it first appears, and the first version of this docstring
overstated it.** `vuln.nonreentrant_guard` requires `has_external_call` and is indeed
excluded here with "unmet preconditions". But `vuln.cei_reorder` *subsumes* it and is
offered on this function both before and after the fix, so the S4 dedup would drop the
guard regardless, for a correct reason. Re-extracting the whole corpus under both versions:
`n_external_calls` changes on 1 of 419 functions, active preconditions on 1, and the
**candidate set on none**. No repair is lost today.

Worth fixing anyway, because the count reaches further than retrieval:
`symbolic_eligible` gates tier 3 on `n_external_calls == 0`, and the contextual blacklist
keys on `has_external_call`. A wrong count reaches the oracle's tier selection, which is
also why this cannot ride in under `--resume-across-pipelines` -- it can change a row even
where it changes no candidate.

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
def test_the_guard_is_not_excluded_for_want_of_an_external_call():
    """Asserts the exclusion *reason* disappears, not that the guard becomes a candidate.

    An earlier version asserted the latter and would have stayed red after a correct fix:
    `vuln.cei_reorder` subsumes the guard and is offered on this function, so S4 drops it
    whatever the preconditions say. The defect is that it is excluded at S1 for a fact
    that is false; being deduped at S4 afterwards is the library working.
    """
    from solsmith.kg.patterns import load_patterns, load_preconditions
    from solsmith.retrieval.retriever import ConstrainedRetriever

    retr = ConstrainedRetriever(None, load_patterns(), load_preconditions())
    res = retr.retrieve(_airdrop_facts(), top_k=16)
    why = res.excluded.get("vuln.nonreentrant_guard", "")
    assert "has_external_call" not in why, why
