"""Known gap: the pipeline never retrieves contract-scoped patterns.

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

Marked `xfail(strict=True)` rather than fixed here, because two corpus sweeps were
running when it was found and changing what the pipeline proposes mid-sweep is how an
artefact set becomes a mix of versions. Strict, so that fixing it fails this test until
the marker is removed -- a known gap that quietly closes is a gap nobody records.
"""
import inspect
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith import optimise as optimise_mod
from solsmith.kg.patterns import load_patterns
from solsmith.kg.schema import PatternScope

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


@pytest.mark.xfail(strict=True,
                   reason="known gap: optimise() never calls retrieve_contract, so "
                          "three gas patterns and one ENABLES edge are unreachable in "
                          "every measured run")
def test_the_pipeline_retrieves_contract_scoped_patterns():
    """A wiring test, deliberately.

    The seam is that one of the retriever's two entry points has no caller in the
    pipeline. Nothing about the retriever's own behaviour is wrong -- both entry points
    are correct and both are unit-tested -- so a test of either would pass while the
    pipeline proposed neither. Checking the call site is what the defect actually is.
    """
    assert "retrieve_contract" in inspect.getsource(optimise_mod.optimise)
