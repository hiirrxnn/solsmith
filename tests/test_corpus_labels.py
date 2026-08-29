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


def test_a_range_pragma_uses_its_lower_bound():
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
    monkeypatch.setattr(mod, "_ingest_one", lambda a: (seen.append(a[0]), ([], None))[1])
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
    monkeypatch.setattr(mod, "_ingest_one", lambda a: ([next(it)], None))
    docs, failures = mod.ingest_corpus(tmp_path)
    assert failures == []
    assert {d.guf for d in docs} == {3}          # every copy sees the global count


def test_a_failing_file_is_recorded_not_raised(tmp_path, monkeypatch):
    from solsmith.kg import corpus as mod

    (tmp_path / "a.sol").write_text("pragma solidity ^0.8.20; contract A {}")
    monkeypatch.setattr(mod, "_ingest_one", lambda a: ([], "SlitherError: nope"))
    docs, failures = mod.ingest_corpus(tmp_path)
    assert docs == [] and len(failures) == 1
    assert "SlitherError" in failures[0][1]
