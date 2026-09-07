"""The pipeline must retrieve contract-scoped patterns, not only function-scoped ones.

`ConstrainedRetriever` has two entry points. `retrieve()` handles FUNCTION-scoped
patterns and is called once per function; `retrieve_contract()` handles CONTRACT-scoped
ones -- declaration rewrites like immutable promotion, struct packing and bitmap role
packing -- and is called once per contract, so the same edit is not proposed as many
times as the contract has functions.

`solsmith analyse` calls both. `optimise()` -- the pipeline behind every experiment in
docs/ -- calls only the first. Three of the sixteen patterns in the library are therefore
unreachable in every measured run:

    gas.immutable_or_constant, gas.struct_packing, gas.bitmap_role_packing

Two consequences worth separating. The gas family is under-represented in every funnel,
which flatters nothing but makes the reported gas numbers a lower bound on what the
library can do. And the ENABLES edge the README leads with --
`vuln.access_control_modifier` ENABLES `gas.bitmap_role_packing`, "the repair creates the
role registry the optimization compacts" -- spans the two scopes, so its synergy bonus is
structurally unreachable in the pipeline: `_value` adds `gamma` for enabled patterns that
are *also selected*, and a contract-scoped pattern is never a candidate to select.

The other ENABLES edge, `gas.cached_array_length -> gas.unchecked_increment`, is
FUNCTION -> FUNCTION and does fire.

Closed once the corpus sweeps in flight had finished -- changing what the pipeline
proposes mid-sweep is how an artefact set becomes a mix of versions. It was held here as
a `xfail(strict=True)` until then, which is what made the fix announce itself: the marker
turned the repair into a failing test until it was removed.
"""
import inspect
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith import optimise as optimise_mod
from solsmith.kg.patterns import load_patterns, load_preconditions
from solsmith.kg.schema import PatternScope
from solsmith.retrieval.constraints import FunctionFacts

CONTRACT_SCOPED = {"gas.immutable_or_constant", "gas.struct_packing",
                   "gas.bitmap_role_packing"}


def test_the_library_really_does_have_contract_scoped_patterns():
    """If this ever fails the gap below is moot, and the docstring is wrong."""
    actual = {p.id for p in load_patterns() if p.scope is PatternScope.CONTRACT}
    assert actual == CONTRACT_SCOPED


def test_the_showcased_synergy_edge_spans_the_two_scopes():
    """Why the gap costs more than three patterns' worth of coverage."""
    patterns = {p.id: p for p in load_patterns()}
    ac = patterns["vuln.access_control_modifier"]
    assert "gas.bitmap_role_packing" in ac.enables
    assert ac.scope is PatternScope.FUNCTION
    assert patterns["gas.bitmap_role_packing"].scope is PatternScope.CONTRACT


def test_the_other_synergy_edge_stays_within_one_scope():
    """So the ENABLES bonus is reachable in the pipeline for that pair, and only it."""
    patterns = {p.id: p for p in load_patterns()}
    a = patterns["gas.cached_array_length"]
    assert "gas.unchecked_increment" in a.enables
    assert a.scope is patterns["gas.unchecked_increment"].scope is PatternScope.FUNCTION


def test_the_pipeline_retrieves_contract_scoped_patterns():
    """A wiring test, deliberately.

    The defect was that one of the retriever's two entry points had no caller in the
    pipeline. Nothing about the retriever's own behaviour was wrong -- both entry points
    are correct and both are unit-tested -- so a test of either passed while the pipeline
    proposed neither. The call site is what the defect actually was.
    """
    src = inspect.getsource(optimise_mod.optimise)
    assert "retrieve_contract" in src


def test_the_contract_round_is_retrieved_once_not_once_per_function():
    """Which is the reason the retriever has two entry points at all.

    A declaration-level rewrite proposed inside the per-function loop would be proposed
    as many times as the contract has functions, and each round would revert the last.
    """
    src = inspect.getsource(optimise_mod.optimise)
    body = src[src.index("fn_facts = extraction.for_contract"):]
    loop_at = body.index("for key, facts, retrieval in rounds")
    assert body.index("retrieve_contract") < loop_at, (
        "retrieve_contract is called inside the per-function loop")


def test_contract_scoped_patterns_are_retrievable_for_a_packable_contract():
    """The behavioural half: the entry point the pipeline now calls does return them."""
    from solsmith.retrieval.retriever import ConstrainedRetriever

    facts = FunctionFacts("C.f", "C.f()", "public", "0.8.20")
    facts.packable_structs = ["S"]
    facts.statevars_written_only_in_ctor = ["owner"]
    res = ConstrainedRetriever(None, load_patterns(), load_preconditions()) \
        .retrieve_contract({"C.f": facts})
    assert res.facts is not None
    assert {c.pattern.id for c in res.candidates} & CONTRACT_SCOPED
