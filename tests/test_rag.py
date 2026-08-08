"""KG-RAG code layer: normalisation, trust, and the three rerank stages.

These are unit tests over constructed documents. They deliberately do not call Slither:
the point is to pin the *decision* semantics of SCPatcher Algorithm 1, which is where
the reranking either does its job or silently degrades to plain k-NN.
"""
from __future__ import annotations

import numpy as np
import pytest

from solsmith.kg.corpus import FunctionDoc, assign_trust, clone_id, normalize, tokenize
from solsmith.retrieval.rag import CodeIndex, Reference, signature_compatible, trust_label

# ──────────────────────────────────────────────────────────── normalisation

def test_identifiers_abstracted_but_keywords_kept():
    toks = tokenize("function foo(uint256 amt) public { return amt; }")
    assert "function" in toks and "public" in toks and "uint256" in toks
    assert "foo" not in toks and "amt" not in toks
    assert toks.count("ID") >= 2


def test_literals_collapse_to_placeholders():
    assert "NUM" in tokenize("uint256 x = 42;")
    assert "STR" in tokenize('revert("nope");')


def test_renaming_alone_produces_the_same_clone_group():
    a = "function transfer(address to, uint256 amt) public { balances[to] += amt; }"
    b = "function send(address dst, uint256 value) public { ledger[dst] += value; }"
    assert clone_id(a) == clone_id(b)


def test_different_control_flow_is_not_a_clone():
    a = "function f(uint256 x) public { if (x > 0) { y = x; } }"
    b = "function f(uint256 x) public { y = x; }"
    assert clone_id(a) != clone_id(b)


def test_comments_and_whitespace_are_irrelevant():
    a = "function f() public { // do it\n  y = 1; }"
    b = "function f() public {\n\n\n    y   =   1;\n}"
    assert normalize(a) == normalize(b)


# ──────────────────────────────────────────────────────────── GUF

def _doc(fid: str, source: str, signature: str = "f()") -> FunctionDoc:
    return FunctionDoc(id=fid, file=f"{fid}.sol", contract="C", name="f",
                       signature=signature, visibility="public", source=source)


def test_guf_counts_the_whole_corpus_not_one_file():
    body = "function f() public { y = 1; }"
    docs = assign_trust([_doc("a", body), _doc("b", body),
                         _doc("c", "function g() public { z = 2; return z; }")])
    assert docs[0].guf == 2 and docs[1].guf == 2
    assert docs[2].guf == 1
    assert docs[0].clone == docs[1].clone != docs[2].clone


def test_trust_label_uses_corpus_relative_cut_points():
    assert trust_label(10, (7, 2)) == "High"
    assert trust_label(3, (7, 2)) == "Med"
    assert trust_label(1, (7, 2)) == "Low"


# ──────────────────────────────────────────────────────── stage 1: signatures

def test_signature_subset_is_compatible():
    assert signature_compatible(("address", "uint256"),
                                ("address", "uint256", "bytes"))


def test_missing_required_type_is_incompatible():
    assert not signature_compatible(("address", "uint256"), ("address",))


def test_repeated_types_are_counted_not_deduplicated():
    # A query needing two addresses is not served by an exemplar taking one.
    assert not signature_compatible(("address", "address"), ("address", "uint256"))
    assert signature_compatible(("address", "address"), ("address", "address"))


def test_query_with_no_parameters_accepts_anything():
    assert signature_compatible((), ("address", "uint256"))


# ──────────────────────────────────────────────────────── stage 2: trust rescoring

def test_frequency_promotes_a_slightly_worse_semantic_match():
    """Eq. 2's whole purpose: community usage outranks raw proximity."""
    near_rare = _doc("rare", "function f() public { a = 1; }")
    far_common = _doc("common", "function f() public { b = 2; }")
    near_rare.guf, far_common.guf = 1, 40
    near_rare.clone, far_common.clone = "c1", "c2"

    # Hand-built vectors: `rare` is strictly closer to the query than `common`.
    query = np.array([[1.0, 0.0]], dtype=np.float32)
    vectors = np.array([[0.9, 0.1], [0.5, 0.5]], dtype=np.float32)

    class Fixed:
        name, dim = "fixed", 2

        def encode(self, texts):
            return query

    index = CodeIndex([near_rare, far_common], vectors, Fixed(), guf_thresholds=(7, 2))
    refs = index.search("anything", "f()", final_k=2)
    assert [r.doc.id for r in refs] == ["common", "rare"]
    assert refs[0].s_sem > refs[1].s_sem          # it really was the farther one


def test_eps_keeps_a_unique_candidate_finite():
    """With eps -> 0 a singleton's score explodes; the default must not do that."""
    doc = _doc("solo", "function f() public { a = 1; }")
    doc.guf, doc.clone = 1, "c1"
    vectors = np.array([[1.0, 0.0]], dtype=np.float32)

    class Fixed:
        name, dim = "fixed", 2

        def encode(self, texts):
            return np.array([[0.0, 1.0]], dtype=np.float32)

    index = CodeIndex([doc], vectors, Fixed(), guf_thresholds=(7, 2))
    ref = index.search("q", "f()")[0]
    assert ref.s_final < 10 * ref.s_sem


# ──────────────────────────────────────────────────────── stage 3: dedup + fallback

def _index_of(docs: list[FunctionDoc]) -> CodeIndex:
    vectors = np.eye(len(docs), dtype=np.float32)

    class Fixed:
        name, dim = "fixed", len(docs)

        def encode(self, texts):
            return np.zeros((1, len(docs)), dtype=np.float32)

    return CodeIndex(docs, vectors, Fixed(), guf_thresholds=(7, 2))


def test_one_reference_per_clone_group():
    body = "function f() public { y = 1; }"
    docs = assign_trust([_doc("a", body), _doc("b", body),
                         _doc("c", "function g() public { z = 2; return z; }")])
    refs = _index_of(docs).search("q", "f()", final_k=3)
    assert len({r.doc.clone for r in refs}) == len(refs)
    assert len(refs) == 2                      # two distinct groups, not three docs


def test_empty_syntactic_filter_falls_back_rather_than_returning_nothing():
    """Algorithm 1 line 8: an empty filtered set reverts to the initial candidates."""
    docs = assign_trust([_doc("a", "function f() public { y = 1; }", "f()")])
    refs = _index_of(docs).search("q", "g(address,uint256,bytes32)")
    assert len(refs) == 1


def test_query_function_is_never_its_own_exemplar():
    docs = assign_trust([_doc("self", "function f() public { y = 1; }"),
                         _doc("other", "function g() public { z = 2; return z; }")])
    refs = _index_of(docs).search("q", "f()", exclude_ids=["self"])
    assert [r.doc.id for r in refs] == ["other"]


def test_final_k_is_respected():
    # Bodies must differ *structurally*: renaming and renumbering alone would put them
    # all in one clone group, and stage 3 would correctly return a single reference.
    bodies = ["function f() public { y = 1; }",
              "function f() public { if (y > 0) { y = 1; } }",
              "function f() public { for (uint256 i; i < n; ++i) { y += i; } }",
              "function f() public { require(y > 0); y = 1; }",
              "function f() public { unchecked { y = y + 1; } }",
              "function f() public { emit E(y); }",
              "function f() public { delete y; }",
              "function f() public { while (y > 0) { y -= 1; } }",
              "function f() public { assembly { sstore(0, 1) } }",
              "function f() public { revert E(); }"]
    docs = assign_trust([_doc(str(i), b) for i, b in enumerate(bodies)])
    assert len({d.clone for d in docs}) == len(bodies)
    assert len(_index_of(docs).search("q", "f()", final_k=3)) == 3


def test_empty_index_returns_no_references():
    idx = CodeIndex([], np.zeros((0, 8), dtype=np.float32), type("E", (), {
        "name": "e", "dim": 8, "encode": lambda self, t: np.zeros((1, 8), np.float32)})())
    assert idx.search("anything") == []


# ──────────────────────────────────────────────────────── index round-trip

def test_index_survives_save_and_load(tmp_path):
    from solsmith.kg.embed import HashingTfidfEncoder

    docs = assign_trust([
        _doc("a", "function transfer(address to, uint256 amt) public { b[to] += amt; }",
             "transfer(address,uint256)"),
        _doc("b", "function burn(uint256 amt) public { total -= amt; }", "burn(uint256)"),
    ])
    index = CodeIndex.build(docs, encoder=HashingTfidfEncoder())
    index.save(tmp_path / "idx")
    loaded = CodeIndex.load(tmp_path / "idx")

    assert len(loaded.docs) == 2
    assert loaded.guf_thresholds == index.guf_thresholds
    np.testing.assert_allclose(loaded.vectors, index.vectors, rtol=1e-6)
    # and the restored idf makes queries reproduce exactly
    a = index.search(docs[0].source, docs[0].signature, exclude_ids=["a"])
    b = loaded.search(docs[0].source, docs[0].signature, exclude_ids=["a"])
    assert [r.doc.id for r in a] == [r.doc.id for r in b]


def test_mismatched_docs_and_vectors_are_rejected():
    with pytest.raises(ValueError):
        CodeIndex([_doc("a", "function f() public {}")],
                  np.zeros((2, 4), dtype=np.float32), None)


# ──────────────────────────────────────────────────────── prompt rendering

def test_reference_block_carries_trust_and_frequency():
    doc = _doc("a", "function f() public { y = 1; }")
    doc.guf = 12
    block = Reference(doc=doc, s_sem=0.4, s_final=0.2, trust="High").to_prompt_block(1)
    assert "Ref 1:" in block and "Trust: High" in block and "Freq: 12" in block
    assert "```solidity" in block


def test_long_exemplars_are_truncated():
    doc = _doc("a", "function f() public {" + " y = 1;" * 500 + "}")
    block = Reference(doc=doc, s_sem=0.1, s_final=0.1, trust="Low").to_prompt_block(
        1, max_chars=200)
    assert "truncated" in block and len(block) < 500
