"""Pattern-aware exemplars: what the prompt's references demonstrate, not only how near.

Three changes to how the patch prompt's exemplars are chosen, each pinned by an ordering
or a value that must come out:

  * the query is the target function's own text, from Slither's span -- the regex slice
    it replaces sent the whole file on 130 of 630 SmartBugs function rounds;
  * the target's own clone group is never retrieved -- the thesis pipeline spent one of
    its three slots on the function itself, or a renamed copy, on 460 of those 630;
  * candidates are ranked by what they hold against what the round wants (the pattern's
    ESTABLISHES plus the target's holds), from the bridge layer's LACKS, before the
    paper's score -- and a function the bridge never analysed is unknown, not clean.

Hand-built vectors fix every distance, so only the stage under test can move a document.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from solsmith.kg.corpus import FunctionDoc, assign_trust, clone_id
from solsmith.kg.embed import HashingTfidfEncoder
from solsmith.retrieval.rag import (
    HOLDS,
    LACKS,
    PROPERTIES_FILE,
    UNKNOWN,
    CodeIndex,
    Reference,
    read_properties,
    write_properties,
)

SIG = "withdraw(uint256)"
# Three structurally different bodies, so three clone groups. The vulnerable one is
# placed *nearest* the query, the safe one farthest: the paper's order puts the bug first.
BODIES = {
    "bug": "function withdraw(uint256 a) public { msg.sender.call.value(a)(); b[msg.sender] -= a; }",
    "unseen": "function withdraw(uint256 a) public { require(a > 0); msg.sender.transfer(a); }",
    "safe": "function withdraw(uint256 a) public { b[msg.sender] -= a; msg.sender.call.value(a)(); }",
}
DIST = {"bug": 0.1, "unseen": 0.5, "safe": 0.9}


class _Fixed:
    name, dim = "fixed", 2

    def encode(self, texts):
        return np.zeros((1, 2), dtype=np.float32)


def _doc(fid: str, source: str) -> FunctionDoc:
    return FunctionDoc(id=fid, file=f"{fid}.sol", contract="C", name="withdraw",
                       signature=SIG, visibility="public", source=source)


def _index(lacks) -> CodeIndex:
    docs = assign_trust([_doc(k, v) for k, v in BODIES.items()])
    vectors = np.array([[DIST[d.id], 0.0] for d in docs], dtype=np.float32)
    return CodeIndex(docs, vectors, _Fixed(), guf_thresholds=(7, 2), lacks=lacks)


# "unseen" is deliberately absent: its file was never analysed by the bridge.
SIDECAR = {"bug": frozenset({"reentrancy_safe", "cei_compliant"}), "safe": frozenset()}


# ──────────────────────────────────────────────────────── the added stage

def test_without_properties_the_order_is_the_papers():
    refs = _index(SIDECAR).search("q", SIG)
    assert [r.doc.id for r in refs] == ["bug", "unseen", "safe"]
    assert [r.standing for r in refs] == [None, None, None]


def test_an_exemplar_that_holds_outranks_a_nearer_one_that_lacks():
    refs = _index(SIDECAR).search("q", SIG, properties={"reentrancy_safe"})
    assert [r.doc.id for r in refs] == ["safe", "unseen", "bug"]
    assert [r.standing for r in refs] == [HOLDS, UNKNOWN, LACKS]


def test_a_function_the_bridge_never_saw_is_unknown_not_clean():
    """Reading an absent line as 'lacks nothing' would rank ~10,000 unanalysed corpus
    functions above functions known to be safe."""
    index = _index(SIDECAR)
    assert index.standing("unseen", {"reentrancy_safe"}) == UNKNOWN
    assert index.standing("safe", {"reentrancy_safe"}) == HOLDS


def test_only_a_wanted_property_demotes():
    """Lacking something the round neither adds nor keeps is not a reason to skip it."""
    lacks = {"bug": frozenset({"return_checked"}), "safe": frozenset(),
             "unseen": frozenset()}
    refs = _index(lacks).search("q", SIG, properties={"reentrancy_safe"})
    assert [r.doc.id for r in refs] == ["bug", "unseen", "safe"]
    assert refs[0].standing == HOLDS


def test_nothing_is_dropped_when_every_candidate_lacks():
    """The paper never returns empty; neither does the added stage."""
    every = {k: frozenset({"reentrancy_safe"}) for k in BODIES}
    refs = _index(every).search("q", SIG, properties={"reentrancy_safe"})
    assert [r.doc.id for r in refs] == ["bug", "unseen", "safe"]
    assert all(r.standing == LACKS for r in refs)


def test_an_index_without_a_sidecar_ignores_properties():
    refs = _index(None).search("q", SIG, properties={"reentrancy_safe"})
    assert [r.doc.id for r in refs] == ["bug", "unseen", "safe"]
    assert [r.standing for r in refs] == [None, None, None]


def test_within_a_tier_an_exemplar_shaped_like_the_target_comes_first():
    """A function that calls nothing is reentrancy-safe vacuously; for a target that
    calls out, the safe exemplar that also calls out is the demonstration."""
    bodies = {"near_inert": "function withdraw(uint256 a) public { b[msg.sender] -= a; }",
              "far_calls": BODIES["safe"]}
    docs = assign_trust([_doc(k, v) for k, v in bodies.items()])
    docs[1].n_external_calls = 1
    vectors = np.array([[0.1, 0.0], [0.9, 0.0]], dtype=np.float32)
    index = CodeIndex(docs, vectors, _Fixed(), guf_thresholds=(7, 2),
                      lacks={"near_inert": frozenset(), "far_calls": frozenset()})
    want = {"reentrancy_safe"}
    assert [r.doc.id for r in index.search("q", SIG, properties=want)] == [
        "near_inert", "far_calls"]
    assert [r.doc.id for r in index.search("q", SIG, properties=want, calls_out=True)] == [
        "far_calls", "near_inert"]
    assert [r.doc.id for r in index.search("q", SIG, properties=want, calls_out=False)] == [
        "near_inert", "far_calls"]
    # Shape never outranks the property: it only breaks ties inside a tier.
    index.lacks = {"near_inert": frozenset(), "far_calls": frozenset({"reentrancy_safe"})}
    assert [r.doc.id for r in index.search("q", SIG, properties=want, calls_out=True)] == [
        "near_inert", "far_calls"]
    # And without the stage there is nothing for it to break: the paper's order.
    assert [r.doc.id for r in index.search("q", SIG, calls_out=True)] == [
        "near_inert", "far_calls"]


def test_the_standing_is_recorded_not_rendered():
    """The prompt is unchanged, so an arm comparing the stage measures the choice alone."""
    doc = _doc("x", BODIES["bug"])
    plain = Reference(doc=doc, s_sem=0.1, s_final=0.1, trust="Low")
    marked = Reference(doc=doc, s_sem=0.1, s_final=0.1, trust="Low", standing=LACKS)
    assert plain.to_prompt_block(1) == marked.to_prompt_block(1)


# ──────────────────────────────────────────────────────── self-exclusion

def test_the_query_function_and_its_renamed_copies_are_never_exemplars():
    """A user's file has no doc id in the index, but its function has a clone id."""
    target = "function withdraw(uint256 a) public { msg.sender.call.value(a)(); b[msg.sender] -= a; }"
    renamed = "function pull(uint256 x) public { msg.sender.call.value(x)(); ledger[msg.sender] -= x; }"
    assert clone_id(target) == clone_id(renamed)
    docs = assign_trust([_doc("self", target), _doc("copy", renamed),
                         _doc("other", BODIES["safe"])])
    vectors = np.array([[0.0, 0.0], [0.05, 0.0], [0.9, 0.0]], dtype=np.float32)
    index = CodeIndex(docs, vectors, _Fixed(), guf_thresholds=(7, 2))
    assert index.search("q", SIG)[0].doc.id in {"self", "copy"}
    refs = index.search("q", SIG, exclude_clones=[clone_id(target)])
    assert [r.doc.id for r in refs] == ["other"]


# ──────────────────────────────────────────────────────── the sidecar on disk

def test_the_sidecar_survives_save_and_load(tmp_path):
    docs = assign_trust([_doc(k, v) for k, v in BODIES.items()])
    built = CodeIndex.build(docs, encoder=HashingTfidfEncoder())
    built.lacks = dict(SIDECAR)
    built.save(tmp_path / "idx")
    assert (tmp_path / "idx" / PROPERTIES_FILE).exists()
    loaded = CodeIndex.load(tmp_path / "idx")
    assert loaded.lacks == SIDECAR
    assert loaded.standing("unseen", {"reentrancy_safe"}) == UNKNOWN


def test_no_sidecar_loads_as_none_not_as_empty(tmp_path):
    """Empty would mean 'every function is unknown'; None means 'nothing to rank by'."""
    docs = assign_trust([_doc(k, v) for k, v in BODIES.items()])
    CodeIndex.build(docs, encoder=HashingTfidfEncoder()).save(tmp_path / "idx")
    assert CodeIndex.load(tmp_path / "idx").lacks is None
    assert read_properties(tmp_path / "idx") is None
    write_properties(tmp_path / "idx", {})
    assert read_properties(tmp_path / "idx") == {}


_spec = importlib.util.spec_from_file_location("kg_extend", ROOT / "scripts" / "kg_extend.py")
kx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(kx)


def test_the_sidecar_joins_on_file_declaring_contract_and_signature(tmp_path):
    bridge = [{"file": "corpus/a.sol", "functions": [
                  {"contract": "Bank", "signature": SIG, "lacks": ["reentrancy_safe"]},
                  {"contract": "Bank", "signature": "deposit()", "lacks": []}]},
              {"file": "corpus/broken.sol", "error": "SlitherError: ..."}]
    docs = [{"id": "1", "file": "corpus/a.sol", "contract": "Bank", "signature": SIG},
            {"id": "2", "file": "corpus/a.sol", "contract": "Bank", "signature": "deposit()"},
            {"id": "3", "file": "corpus/a.sol", "contract": "Other", "signature": SIG},
            {"id": "4", "file": "corpus/broken.sol", "contract": "X", "signature": SIG}]
    rows = kx.sidecar_rows(bridge, docs)
    assert rows == {"1": ["reentrancy_safe"], "2": []}

    work, index = tmp_path / "work", tmp_path / "idx"
    work.mkdir()
    index.mkdir()
    (work / "bridge.jsonl").write_text("".join(json.dumps(r) + "\n" for r in bridge))
    (index / "docs.jsonl").write_text("".join(json.dumps(d) + "\n" for d in docs))
    assert kx.main(["--work", str(work), "sidecar", "--index", str(index)]) == 0
    assert read_properties(index) == {"1": frozenset({"reentrancy_safe"}),
                                      "2": frozenset()}


# ──────────────────────────────────────────────────────── the pipeline's query

TWO_CONTRACTS = """// SPDX-License-Identifier: MIT
pragma solidity ^0.8.0;

contract Attacker {
  function withdraw() public {
    payable(msg.sender).transfer(1);
  }
}

contract Victim {
  mapping(address => uint256) balances;
  function withdraw() public {
    uint256 amount = balances[msg.sender];
    (bool ok, ) = msg.sender.call{value: amount}("");
    require(ok);
    balances[msg.sender] = 0;
  }
}
"""


@pytest.fixture
def two_contracts(tmp_path, toolchain, monkeypatch):
    from slither import Slither

    monkeypatch.chdir(tmp_path)                  # crytic-compile writes beside the cwd
    path = tmp_path / "Two.sol"
    path.write_text(TWO_CONTRACTS)
    return Slither(str(path))


def test_the_query_is_the_declaring_contracts_function(two_contracts):
    """Two-space indent and a name two contracts share: the regex slice finds nothing,
    and the thesis pipeline then queried with the whole file."""
    from solsmith.optimise import _declared_source, _function_source

    assert _function_source(TWO_CONTRACTS, "Victim.withdraw()") is None
    victim = _declared_source(two_contracts, "Victim.withdraw()")
    attacker = _declared_source(two_contracts, "Attacker.withdraw()")
    assert victim.startswith("function withdraw()") and "balances[msg.sender] = 0" in victim
    assert "transfer(1)" in attacker and "balances" not in attacker
    assert "pragma" not in victim


def test_a_contract_scope_round_has_no_function_to_quote(two_contracts):
    from solsmith.optimise import _declared_source

    assert _declared_source(two_contracts, "Victim <contract scope>") is None
    assert _declared_source(None, "Victim.withdraw()") is None
    assert _declared_source(two_contracts, "Victim.nonexistent()") is None


def test_the_round_wants_what_the_plan_adds_and_what_the_target_keeps():
    from solsmith.optimise import _wanted_properties

    plan = SimpleNamespace(patches=[
        SimpleNamespace(pattern=SimpleNamespace(establishes=["reentrancy_safe",
                                                             "cei_compliant"])),
        SimpleNamespace(pattern=SimpleNamespace(establishes=[]))])
    facts = SimpleNamespace(holds_properties={"return_checked"})
    assert _wanted_properties(plan, facts) == {"reentrancy_safe", "cei_compliant",
                                               "return_checked"}


# ──────────────────────────────────────────────────────── wired into optimise()

def _drive(monkeypatch, tmp_path, ablation: str, sidecar: bool):
    """Run optimise() on Vault far enough to see every retrieval it asks for.

    Forge is stubbed and the rule library made to no-op, so every round ends at the
    patcher and nothing reaches the verifier; Slither and the planner are real.
    """
    from solsmith import optimise as opt
    from solsmith.agents.patcher import DeterministicPatcher, PatchResult
    from solsmith.verify.forge import ForgeFeedback, ForgeRunner

    docs = assign_trust([_doc(k, v) for k, v in BODIES.items()])
    built = CodeIndex.build(docs, encoder=HashingTfidfEncoder())
    built.lacks = dict(SIDECAR) if sidecar else None
    built.save(tmp_path / "idx")

    monkeypatch.setattr(ForgeRunner, "build", lambda self: (True, []))
    monkeypatch.setattr(ForgeRunner, "measure",
                        lambda self, contract=None, stop_on_failure=False:
                        ForgeFeedback(compiled=True, deploy_gas=1))
    monkeypatch.setattr(DeterministicPatcher, "apply",
                        lambda self, plan, facts, source, contract, holds, references=None:
                        PatchResult(source=source, applied=[], notes="", raw=""))
    asked: list[tuple[str, str, dict]] = []

    def capture(self, query_source, query_signature="", **kw):
        asked.append((query_source, query_signature, kw))
        return []

    monkeypatch.setattr(CodeIndex, "search", capture)
    events: list[dict] = []
    report = opt.optimise(ROOT / "fixtures" / "Vault.sol", patcher_kind="deterministic",
                          index_path=tmp_path / "idx", ablation=ablation,
                          on_event=events.append)
    starts = [e for e in events if e["stage"] == "round_start"]
    return report, asked, starts


def test_optimise_asks_for_the_function_without_itself_and_names_what_it_wants(
        monkeypatch, tmp_path, toolchain):
    from solsmith.kg.patterns import load_patterns

    report, asked, starts = _drive(monkeypatch, tmp_path, "full", sidecar=False)
    assert asked and len(asked) == len(starts)
    original = (ROOT / "fixtures" / "Vault.sol").read_text()
    establishes = {p.id: set(p.establishes) for p in load_patterns()}
    for (query, signature, kw), start in zip(asked, starts):
        if "<contract scope>" in start["function"]:
            assert query == original and list(kw["exclude_clones"]) == []
            continue
        name = start["function"].split(".", 1)[1].split("(")[0]
        # `constructor(...)`, `receive()` and `fallback()` carry no `function` keyword.
        assert query.lstrip().startswith((f"function {name}", name)), query[:80]
        assert "pragma" not in query
        assert list(kw["exclude_clones"]) == [clone_id(query)]
        wanted = set(kw["properties"])
        for pid in start["patterns"]:
            assert establishes[pid] <= wanted, (pid, wanted)
        assert isinstance(kw["calls_out"], bool)
    # No sidecar beside the index: said, not silently skipped.
    assert any("no exemplar properties" in n for n in report.notes)


def test_the_ablation_arm_asks_for_no_properties(monkeypatch, tmp_path, toolchain):
    report, asked, _ = _drive(monkeypatch, tmp_path, "no_exemplar_properties", sidecar=True)
    assert asked
    assert all(list(kw["properties"]) == [] for _q, _s, kw in asked)
    assert all(kw["calls_out"] is None for _q, _s, kw in asked)
    # The query fix and self-exclusion are not the mechanism this arm removes.
    assert any(list(kw["exclude_clones"]) for _q, _s, kw in asked)
    assert not any("no exemplar properties" in n for n in report.notes)
