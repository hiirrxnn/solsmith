"""Multi-version ingestion and labelled corpora.

Both of these change what the corpus *contains*, which makes them upstream of every
retrieval number the thesis reports.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.kg.corpus import LABEL_MARKER, installed_solc, label_for, solc_for_pragma

# ───────────────────────────────────────────── pragma dispatch

def test_a_caret_pragma_picks_the_newest_patch_in_that_line():
    if not any(v[:2] == (0, 4) for v in installed_solc()):
        return                                    # legacy compilers not provisioned here
    got = solc_for_pragma("pragma solidity ^0.4.24;")
    assert got is not None and "0.4." in got.name


def test_a_range_pragma_stays_within_its_range():
    if not any(v[:2] == (0, 4) for v in installed_solc()):
        return
    got = solc_for_pragma("pragma solidity >=0.4.22 <0.6.0;")
    assert got is not None and "0.4." in got.name


def test_a_modern_pragma_picks_a_modern_compiler():
    got = solc_for_pragma("pragma solidity ^0.8.20;")
    assert got is not None and "0.8." in got.name


def test_source_without_a_pragma_selects_nothing():
    assert solc_for_pragma("contract C {}") is None


def test_an_uninstalled_line_selects_nothing():
    assert solc_for_pragma("pragma solidity ^0.3.0;") is None


# ───────────────────────────────────────────── label marker

def test_a_marked_corpus_labels_by_its_top_level_directory(tmp_path):
    root = tmp_path / "sb"
    (root / "reentrancy").mkdir(parents=True)
    (root / LABEL_MARKER).touch()
    f = root / "reentrancy" / "dao.sol"
    f.write_text("contract C {}")
    assert label_for(f) == "reentrancy"


def test_an_unmarked_corpus_yields_no_labels(tmp_path):
    """Labelling every corpus by directory turns OpenZeppelin's module names into
    'vulnerability classes' and the labelled evaluation then reports precision over
    categories that do not mean anything."""
    root = tmp_path / "oz"
    (root / "token" / "ERC721").mkdir(parents=True)
    f = root / "token" / "ERC721" / "ERC721.sol"
    f.write_text("contract C {}")
    assert label_for(f) == ""


def test_a_file_directly_under_the_marker_has_no_class(tmp_path):
    root = tmp_path / "sb"
    root.mkdir()
    (root / LABEL_MARKER).touch()
    f = root / "loose.sol"
    f.write_text("contract C {}")
    assert label_for(f) == ""


def test_the_nearest_marked_ancestor_wins(tmp_path):
    outer = tmp_path / "corpus"
    inner = outer / "smartbugs"
    (inner / "arithmetic").mkdir(parents=True)
    (inner / LABEL_MARKER).touch()
    f = inner / "arithmetic" / "overflow.sol"
    f.write_text("contract C {}")
    assert label_for(f) == "arithmetic"


# ───────────────────────────────────────────── labelled evaluation

def _index(labels: list[str]):
    import numpy as np

    from solsmith.kg.corpus import FunctionDoc
    from solsmith.retrieval.rag import CodeIndex

    docs, vecs = [], []
    for i, lab in enumerate(labels):
        docs.append(FunctionDoc(id=str(i), file=f"{i}.sol", contract="C", name="f",
                                signature="f()", visibility="public",
                                source=f"function f{i}() public {{}}", label=lab))
        # same-label documents are placed adjacent, different labels far apart
        vecs.append([labels.index(lab) * 10.0, i * 0.01])
    return CodeIndex(docs, np.array(vecs, dtype="float32"),
                     type("E", (), {"name": "e", "dim": 2,
                                    "encode": lambda self, t: np.zeros((1, 2), "float32")})())


def test_perfect_clustering_scores_above_chance():
    from scripts.eval_retrieval import evaluate_labelled

    m = evaluate_labelled(_index(["a"] * 8 + ["b"] * 8), k=3)
    assert m["precision@3"] == 1.0
    assert m["lift"] > 0


def test_an_unlabelled_index_is_reported_as_such():
    from scripts.eval_retrieval import evaluate_labelled

    assert evaluate_labelled(_index(["", "", ""]))["n_queries"] == 0


def test_precision_is_reported_against_the_class_base_rate():
    """With unevenly sized classes a raw precision number is unreadable: on this corpus
    guessing the majority class alone already scores 0.48."""
    from scripts.eval_retrieval import evaluate_labelled

    m = evaluate_labelled(_index(["a"] * 15 + ["b"] * 5), k=3)
    assert 0 < m["chance"] < 1
    assert abs(m["lift"] - (m["precision@3"] - m["chance"])) < 1e-9


# ───────────────────────────────────────────── corpus scale

def test_oversized_sources_are_skipped(tmp_path, monkeypatch):
    """One pathological file should not be able to stall a 5,000-contract walk."""
    from solsmith.kg import corpus as mod

    big = tmp_path / "big.sol"
    big.write_text("contract C {}" + " " * (mod.MAX_SOURCE_BYTES + 10))
    small = tmp_path / "small.sol"
    small.write_text("pragma solidity ^0.8.20; contract S {}")

    seen = []
    monkeypatch.setattr(mod, "_ingest_one", lambda a: (seen.append(a[0]), ([], [], None))[1])
    mod.ingest_corpus(tmp_path)
    assert str(small) in seen
    assert str(big) not in seen


def test_trust_is_assigned_after_every_file_not_per_worker(tmp_path, monkeypatch):
    """Frequency is *global* usage frequency; a per-worker count would be meaningless,
    so the trust pass has to wait until the whole corpus is in."""
    from solsmith.kg import corpus as mod

    body = "function f() public { y = 1; }"
    rows = [{"id": str(i), "file": f"{i}.sol", "contract": "C", "name": "f",
             "signature": "f()", "visibility": "public", "source": body}
            for i in range(3)]
    for i in range(3):
        (tmp_path / f"{i}.sol").write_text("pragma solidity ^0.8.20; contract C {}")

    it = iter(rows)
    monkeypatch.setattr(mod, "_ingest_one", lambda a: ([next(it)], [], None))
    docs, failures = mod.ingest_corpus(tmp_path)
    assert failures == []
    assert {d.guf for d in docs} == {3}          # every copy sees the global count


def test_a_failing_file_is_recorded_not_raised(tmp_path, monkeypatch):
    from solsmith.kg import corpus as mod

    (tmp_path / "a.sol").write_text("pragma solidity ^0.8.20; contract A {}")
    monkeypatch.setattr(mod, "_ingest_one", lambda a: ([], [], "SlitherError: nope"))
    docs, failures = mod.ingest_corpus(tmp_path)
    assert docs == [] and len(failures) == 1
    assert "SlitherError" in failures[0][1]


# ───────────────────────────────────────────── code-layer graph

def _fn(**kw):
    from solsmith.kg.corpus import FunctionDoc
    base = dict(id="f1", file="a.sol", contract="C", name="f", signature="f()",
                visibility="public", source="function f() public {}", contract_id="c1")
    base.update(kw)
    return FunctionDoc(**base)


def _contract(**kw):
    from solsmith.kg.corpus import ContractDoc
    base = dict(id="c1", name="C", file="a.sol",
                state_vars=[{"name": "total", "type": "uint256", "visibility": "public",
                             "is_constant": False, "is_immutable": False}])
    base.update(kw)
    return ContractDoc(**base)


def test_the_code_layer_has_edges_not_just_nodes():
    """104k Function nodes with no relations is a vector store, not a knowledge graph."""
    from collections import Counter

    from solsmith.kg.corpus import graph_elements

    funcs = [_fn(reads=["total"], writes=["total"], modifiers=["onlyOwner"])]
    nodes, edges = graph_elements(funcs, [_contract()])
    labels = Counter(n["__label"] for n in nodes)
    rels = Counter(e["rel"] for e in edges)
    assert labels["Contract"] == 1 and labels["StateVar"] == 1 and labels["Function"] == 1
    assert rels["OWNS"] == 1 and rels["DECLARES"] == 1
    assert rels["READS"] == 1 and rels["WRITES"] == 1 and rels["GUARDED_BY"] == 1


def test_calls_resolve_only_inside_the_declaring_contract():
    """A same-named function in another contract is an *external* call with different
    semantics; inventing an edge to it would be worse than having none."""
    from solsmith.kg.corpus import graph_elements

    a = _fn(id="f1", signature="a()", calls=["b()"], contract_id="c1")
    b = _fn(id="f2", signature="b()", contract_id="c1")
    other = _fn(id="f3", signature="b()", contract_id="c2", contract="D")
    _, edges = graph_elements([a, b, other], [_contract(), _contract(id="c2", name="D")])
    calls = [e for e in edges if e["rel"] == "CALLS"]
    assert len(calls) == 1
    assert calls[0]["src"] == "f1" and calls[0]["dst"] == "f2"


def test_a_call_to_a_function_outside_the_corpus_yields_no_edge():
    from solsmith.kg.corpus import graph_elements

    _, edges = graph_elements([_fn(calls=["nowhere()"])], [_contract()])
    assert not [e for e in edges if e["rel"] == "CALLS"]


def test_a_read_of_an_unknown_variable_yields_no_edge():
    """Inherited state is owned by a base contract we may not have ingested."""
    from solsmith.kg.corpus import graph_elements

    _, edges = graph_elements([_fn(reads=["inherited"])], [_contract()])
    assert not [e for e in edges if e["rel"] == "READS"]


def test_a_modifier_node_is_emitted_once_per_contract():
    from solsmith.kg.corpus import graph_elements

    funcs = [_fn(id="f1", signature="a()", modifiers=["onlyOwner"]),
             _fn(id="f2", signature="b()", modifiers=["onlyOwner"])]
    nodes, edges = graph_elements(funcs, [_contract()])
    assert sum(n["__label"] == "Modifier" for n in nodes) == 1
    assert sum(e["rel"] == "GUARDED_BY" for e in edges) == 2


def test_every_emitted_relation_is_in_the_schema_vocabulary():
    from solsmith.kg.corpus import graph_elements
    from solsmith.kg.schema import RELATIONSHIPS

    funcs = [_fn(reads=["total"], writes=["total"], modifiers=["m"], calls=["f()"])]
    _, edges = graph_elements(funcs, [_contract()])
    for e in edges:
        assert e["rel"] in RELATIONSHIPS, e["rel"]


# ───────────────────────────────────────────── exact pins and ranges

def test_an_exact_pin_is_honoured_not_treated_as_a_lower_bound():
    """`pragma solidity 0.4.25;` was handed 0.4.26 and refused to compile.

    The matcher kept only the major/minor line and took the newest patch in it, which is
    right for `^0.4.24` and wrong for a pin. Three SmartBugs contracts were lost before
    planning by it in the October re-measurement.
    """
    if (0, 4, 25) not in installed_solc() or (0, 4, 26) not in installed_solc():
        return
    got = solc_for_pragma("pragma solidity 0.4.25;")
    assert got is not None and got.name == "solc-0.4.25"


def test_pragma_constraints_are_evaluated_as_constraints():
    from solsmith.kg.corpus import pragma_allows

    assert pragma_allows("0.4.25", (0, 4, 25))
    assert not pragma_allows("0.4.25", (0, 4, 26))
    assert pragma_allows("=0.4.25", (0, 4, 25))
    assert pragma_allows("^0.4.24", (0, 4, 26))
    assert not pragma_allows("^0.4.24", (0, 4, 23))
    assert not pragma_allows("^0.4.24", (0, 5, 0))
    assert pragma_allows("~0.4.24", (0, 4, 26))
    assert not pragma_allows("~0.4.24", (0, 5, 17))
    assert pragma_allows(">=0.4.22 <0.6.0", (0, 5, 17))
    assert not pragma_allows(">=0.4.22 <0.6.0", (0, 6, 0))
    assert pragma_allows(">0.4.99 <0.6.0 || ^0.8.0", (0, 8, 36))
    assert not pragma_allows(">=0.5.0", (0, 4, 26))


def test_a_range_takes_its_lowest_line_not_the_newest_compiler_inside_it():
    """`>=0.4.22 <0.6.0` is 0.4 code that tolerates 0.5; 0.5's breaking changes rarely
    survive contact with it, so the 0.4 line is chosen even though 0.5.17 satisfies."""
    if (0, 4, 26) not in installed_solc() or (0, 5, 17) not in installed_solc():
        return
    got = solc_for_pragma("pragma solidity >=0.4.22 <0.6.0;")
    assert got is not None and got.name == "solc-0.4.26"
