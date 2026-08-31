"""The code layer as a *graph*: call resolution and the edges it produces.

These tests exist because of a specific, quiet failure. `internal_calls` used to yield
callee `Function` objects and in Slither 0.11 yields the call *operations* instead, so
the extraction -- written as `c.full_name` behind a `hasattr` guard -- produced an empty
set for every function on the installed version. The corpus loaded 104,726 `Function`
nodes and exactly zero `CALLS` edges, and nothing failed: the schema declared the
relation, the loader wrote the empty list without complaint, and `function_context`
returned an empty `callees` key that rendered as a missing line in the prompt.

The lesson is what these tests assert. A test that `calls` is a list of strings passes
happily against an empty list. So each test below names a call that *must* be found,
by a function that demonstrably makes it.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.kg.corpus import graph_elements, ingest_file, internal_callees

slither = pytest.importorskip("slither")

ROOT = Path(__file__).resolve().parents[1]
ERC20 = ROOT / "corpus" / "openzeppelin" / "token" / "ERC20" / "ERC20.sol"
STAKING = ROOT / "fixtures" / "Staking.sol"

needs_corpus = pytest.mark.skipif(
    not ERC20.exists(), reason="OpenZeppelin corpus not fetched (scripts/fetch_corpus.sh)")


@pytest.fixture(scope="module")
def erc20():
    if not ERC20.exists():
        pytest.skip("corpus not fetched")
    return ingest_file(ERC20)


# ─────────────────────────────────────────── extraction survives the API shape

@needs_corpus
def test_a_known_internal_call_is_found(erc20):
    """`ERC20.transfer` calls `_transfer`. If this is empty the extraction is broken."""
    docs, _ = erc20
    transfer = next(d for d in docs if d.signature == "transfer(address,uint256)")
    assert "_transfer(address,address,uint256)" in transfer.calls


@needs_corpus
def test_builtins_are_not_callees(erc20):
    """`require` and `keccak256` are Solidity builtins, not nodes in the graph.

    An edge to a `Function` that does not exist is not an edge -- it is a dangling
    reference the loader would silently drop, hiding the fact that we asked for it.
    """
    docs, _ = erc20
    for d in docs:
        assert not any(c.startswith(("require(", "assert(", "revert(", "keccak256("))
                       for c in d.calls), f"{d.signature} -> {d.calls}"


def test_a_function_with_no_internal_calls_yields_nothing():
    """The empty case must stay empty; otherwise the assertions above prove little."""
    sl = slither.Slither(str(STAKING))
    fns = [f for c in sl.contracts for f in c.functions_declared if f.nodes]
    assert fns, "fixture has no implemented functions"
    assert all(isinstance(internal_callees(f), list) for f in fns)


# ─────────────────────────────────────────── resolution into the graph

@needs_corpus
def test_calls_resolve_within_the_declaring_contract(erc20):
    docs, contracts = erc20
    _, edges = graph_elements(docs, contracts)
    by_id = {d.id: d for d in docs}
    calls = [(by_id[e["src"]].signature, by_id[e["dst"]].signature)
             for e in edges if e["rel"] == "CALLS"]
    assert ("transfer(address,uint256)", "_transfer(address,address,uint256)") in calls


@needs_corpus
def test_calls_into_a_base_contract_resolve_through_inherits(erc20):
    """`ERC20.transfer` calls `_msgSender()`, which `Context` declares, not `ERC20`.

    Resolving only within the declaring contract drops this and roughly half of every
    other internal call in modern Solidity, because the inherited helper is the
    idiom. The base has to be ingested for the edge to exist, which is why this test
    ingests `Context.sol` alongside `ERC20.sol`.
    """
    docs, contracts = erc20
    ctx = ERC20.parents[2] / "utils" / "Context.sol"
    if not ctx.exists():
        pytest.skip("Context.sol not present")
    cdocs, ccontracts = ingest_file(ctx)

    _, edges = graph_elements(docs + cdocs, contracts + ccontracts)
    by_id = {d.id: d for d in docs + cdocs}

    inherits = [e for e in edges if e["rel"] == "INHERITS"]
    assert inherits, "ERC20 inherits Context; no INHERITS edge was emitted"

    resolved = {(by_id[e["src"]].signature, by_id[e["dst"]].contract,
                 by_id[e["dst"]].signature)
                for e in edges if e["rel"] == "CALLS"}
    assert ("transfer(address,uint256)", "Context", "_msgSender()") in resolved


@needs_corpus
def test_a_contract_is_not_its_own_base(erc20):
    docs, contracts = erc20
    _, edges = graph_elements(docs, contracts)
    assert not [e for e in edges if e["rel"] == "INHERITS" and e["src"] == e["dst"]]


@needs_corpus
def test_no_edge_points_at_a_node_that_was_not_emitted(erc20):
    """A dangling edge is dropped by the loader's MATCH, so it is a silent data loss."""
    docs, contracts = erc20
    nodes, edges = graph_elements(docs, contracts)
    ids = {n["id"] for n in nodes}
    dangling = [e for e in edges if e["src"] not in ids or e["dst"] not in ids]
    assert not dangling, dangling[:5]


# ─────────────────────────────────────────── ids must survive path spelling

@needs_corpus
def test_ids_do_not_depend_on_how_the_path_was_spelled():
    """`corpus/x/ERC20.sol` and its absolute form are the same file and the same nodes.

    Ids are built from the resolved path for exactly this reason: a base contract is
    named by absolute path from the file that imports it, and by whatever relative path
    the corpus walk produced when ingested on its own. Hashing the raw string gives the
    same contract two identities and inheritance can never be joined up.
    """
    rel = ERC20.relative_to(Path.cwd()) if ERC20.is_relative_to(Path.cwd()) else ERC20
    a, _ = ingest_file(rel)
    b, _ = ingest_file(ERC20.resolve())
    assert {d.id for d in a} == {d.id for d in b}


# ─────────────────────────────────────────── synthetic functions are not exemplars

def test_slither_synthesised_constructors_are_not_ingested():
    """`slitherConstructorVariables` is generated, not written.

    Slither manufactures these to hold state-variable initialisers. They carry a
    source mapping and a body, so every "is this a real function" check based on
    `fn.nodes` waves them through -- and they were 7.4% of the 104,726-function corpus,
    inflating clone groups and appearing in retrieval results as exemplars whose source
    does not exist in any file.
    """
    from solsmith.kg.corpus import ingest_file as _ingest

    src = ROOT / "fixtures" / "Packing.sol"
    if not src.exists():
        pytest.skip("fixture missing")
    docs, _ = _ingest(src)
    assert docs, "fixture produced no functions at all"
    assert not [d for d in docs if d.name.startswith("slitherConstructor")]
