"""`scripts/kg_extend.py`: the edges that join the graph's two layers, and the verdicts.

The loader itself writes to the live graph, so it is not exercised here. What is tested is
everything that decides *what* it writes: how a round recorded in an artefact is split
into a function and a reason, which rounds count as the oracle's knowledge, and that the
counts it extracts from the real campaign artefacts are the thesis's own.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_spec = importlib.util.spec_from_file_location("kg_extend", ROOT / "scripts" / "kg_extend.py")
kx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(kx)


def test_a_round_splits_on_the_first_colon_not_the_last():
    """The reason after a signature often carries its own colons."""
    text = ("Wallet.PushBonusCode(uint256): equivalence not established: "
            "mode=CONDITIONAL tier=T2_FUZZ")
    assert kx.split_round(text) == (
        "Wallet.PushBonusCode(uint256)",
        "equivalence not established: mode=CONDITIONAL tier=T2_FUZZ")


@pytest.mark.parametrize("key, expected", [
    ("Vault.ratio(uint256)", ("Vault", "ratio(uint256)")),
    ("Vault.f((uint256,address)[])", ("Vault", "f((uint256,address)[])")),
    ("Vault <contract scope>", ("Vault", None)),
])
def test_a_round_names_a_function_or_a_contract(key, expected):
    assert kx.split_key(key) == expected


def _row(**over):
    row = {"path": "corpus/smartbugs/x.sol", "accepted_patterns": [], "tiers": [],
           "reject_details": [], "reject_reasons": []}
    row.update(over)
    return row


def test_only_what_the_oracle_decided_becomes_a_verdict():
    """A patcher no-op is a fact about the patcher, not about the code."""
    row = _row(
        accepted_patterns=["W.f(): vuln.cei_reorder, gas.storage_to_memory_cache",
                           "W <contract scope>: gas.immutable_or_constant"],
        tiers=["T2_FUZZ", "T3_SYMBOLIC"],
        reject_details=["W.g(): patcher returned the source unchanged",
                        "W.h(): an honest caller was locked out: the original served h()",
                        "W.k(): undecided: no actor could rob the original"],
        reject_reasons=["patcher no-op", "equivalence: honest caller locked out",
                        "equivalence: actor blind (undecided)"])
    vs = kx.verdict_records(row, "rules")
    assert [(v["outcome"], v["signature"]) for v in vs] == [
        ("accepted", "f()"), ("accepted", None), ("refuted", "h()"), ("undecided", "k()")]
    first, scoped, locked, _ = vs
    assert first["patterns"] == ["vuln.cei_reorder", "gas.storage_to_memory_cache"]
    assert first["mode"] == "CONDITIONAL" and first["tier"] == "T2_FUZZ"
    assert scoped["mode"] == "STRICT" and scoped["tier"] == "T3_SYMBOLIC"
    assert locked["reason"] == "lock-out" and locked["patterns"] == []
    assert len({v["id"] for v in vs}) == len(vs), "verdict ids collide"


def test_a_tier_is_not_guessed_when_the_lists_disagree():
    row = _row(accepted_patterns=["W.f(): gas.x", "W.g(): gas.y"], tiers=["T2_FUZZ"])
    assert [v["tier"] for v in kx.verdict_records(row, "rules")] == [None, None]


def test_verdict_ids_are_stable_across_runs():
    """`load` is idempotent only if the same round gets the same id every time."""
    row = _row(accepted_patterns=["W.f(): gas.x"], tiers=["T2_FUZZ"])
    assert kx.verdict_records(row, "llm")[0]["id"] == kx.verdict_records(row, "llm")[0]["id"]
    assert kx.verdict_records(row, "llm")[0]["id"] != kx.verdict_records(row, "rules")[0]["id"]


@pytest.mark.parametrize("arm, expected", [
    # The thesis's own figures (docs/RESULTS.md): the rule library ships 338 rounds a
    # detector-only verifier would accept -- 119 accepted, 30 refuted (22 lock-out,
    # 5 benign, 3 vacuous), 188 undecided, 1 inconclusive; the model ships 431.
    ("rules", {"accepted": 119, "lock-out": 22, "benign divergence": 5, "vacuous": 3,
               "no actor could rob the original": 188, "no tier concluded": 1}),
    ("llm", {"accepted": 131, "lock-out": 27, "benign divergence": 11, "vacuous": 6,
             "no actor could rob the original": 254, "no tier concluded": 2}),
])
def test_the_verdicts_extracted_are_the_thesis_numbers(arm, expected):
    path = ROOT / kx.ARMS[arm]
    if not path.exists():
        pytest.skip(f"{path.name} is not in this checkout")
    rows = json.loads(path.read_text())["rows"]
    got = Counter(v["reason"] or v["outcome"]
                  for row in rows for v in kx.verdict_records(row, arm))
    assert dict(got) == expected


@pytest.mark.parametrize("chosen, detected, expected", [
    # What corpus ingest passes: the binary. The first load read this as "no version".
    ("/x/.solc-select/artifacts/solc-0.4.26/solc-0.4.26",
     "/x/.solc-select/artifacts/solc-0.4.26/solc-0.4.26", "0.4.26"),
    (None, "0.8.20", "0.8.20"),
    (None, "0.5.17+commit.d19bba13", "0.5.17"),
    (None, "", ""),
])
def test_the_compiler_is_recorded_as_a_version_not_a_path(chosen, detected, expected):
    assert kx.compiler_version(chosen, detected) == expected


def test_a_path_version_satisfies_the_range_once_recorded_as_a_version():
    """The defect end to end: the evaluator refuses a path and accepts what it names."""
    from solsmith.retrieval.constraints import REGISTRY, FunctionFacts

    def facts(v):
        return FunctionFacts(fid="C.f()", signature="f()", visibility="public", solc_version=v)

    path = "/a/solc-0.4.26/solc-0.4.26"
    below = {"max": "0.8.0"}
    assert REGISTRY["solc_version_range"](facts(path), below) is False
    assert REGISTRY["solc_version_range"](facts(kx.compiler_version(path, path)), below) is True
