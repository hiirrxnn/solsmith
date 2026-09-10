"""A round must be planned for a function the target contract inherits.

`FactExtractor` keys facts by the *declaring* contract and `for_contract` filters by
prefix, so `VaultProxy` received facts for `Vault`, `deposit` and `withdraw` -- and never
for `proxy`, the inherited function holding the unchecked low-level call that put the
file in the corpus. The pipeline then spent three rounds on the wrong functions and
reported `patcher no-op`.

This is the third place the same asymmetry appeared, and the reason it is worth a test of
its own. `select_target` counts `functions_entry_points`, which Slither resolves through
inheritance, so it correctly chose `VaultProxy` over `Proxy` (5 entrypoints to 2).
`DeterministicPatcher._body` was a regex over source text and did not, until it was
taught to walk `is` clauses. And fact extraction iterated `functions_declared`. Each layer
answered "which functions belong to this contract?" differently, and only the composition
was wrong -- so fixing two of the three changed nothing measurable at corpus scale, which
is exactly what the artefacts showed.

An override in the derived contract must win over the base: two functions with one
signature is one function, and planning a round against the shadowed body would repair
code that never runs.
"""
from __future__ import annotations

import pytest

from solsmith.kg.facts import ExtractionResult, FunctionFacts


def _facts(sig: str) -> FunctionFacts:
    return FunctionFacts(sig, sig, "public", "0.4.26")


def _result() -> ExtractionResult:
    r = ExtractionResult()
    r.contracts = ["Proxy", "VaultProxy"]
    r.bases = {"VaultProxy": ["Proxy"], "Proxy": []}
    r.facts = {
        "Proxy.transferOwner(address)": _facts("Proxy.transferOwner(address)"),
        "Proxy.proxy(address,bytes)": _facts("Proxy.proxy(address,bytes)"),
        "VaultProxy.deposit()": _facts("VaultProxy.deposit()"),
        "VaultProxy.withdraw(uint256)": _facts("VaultProxy.withdraw(uint256)"),
    }
    return r


def test_the_inherited_function_gets_a_round():
    keys = _result().for_contract("VaultProxy")
    assert any(k.endswith("proxy(address,bytes)") for k in keys), (
        "the function carrying the vulnerability was never planned against")


def test_the_contracts_own_functions_are_still_there():
    keys = _result().for_contract("VaultProxy")
    assert "VaultProxy.deposit()" in keys
    assert "VaultProxy.withdraw(uint256)" in keys


def test_the_base_alone_is_unaffected():
    """Targeting the base must not drag in the derived contract's functions."""
    keys = _result().for_contract("Proxy")
    assert "Proxy.proxy(address,bytes)" in keys
    assert not any("deposit" in k for k in keys)


def test_an_override_wins_over_the_base():
    r = _result()
    r.facts["VaultProxy.proxy(address,bytes)"] = _facts("VaultProxy.proxy(address,bytes)")
    keys = r.for_contract("VaultProxy")
    proxies = [k for k in keys if k.endswith("proxy(address,bytes)")]
    assert proxies == ["VaultProxy.proxy(address,bytes)"], (
        f"the shadowed base body would also be repaired: {proxies}")


def test_a_two_level_chain_is_walked():
    r = _result()
    r.bases = {"VaultProxy": ["Middle"], "Middle": ["Proxy"], "Proxy": []}
    assert any(k.endswith("proxy(address,bytes)") for k in r.for_contract("VaultProxy"))


def test_a_cycle_terminates():
    r = _result()
    r.bases = {"VaultProxy": ["Proxy"], "Proxy": ["VaultProxy"]}
    assert r.for_contract("VaultProxy")          # must not hang


def test_an_unknown_contract_yields_nothing():
    assert _result().for_contract("NoSuchContract") == {}


@pytest.mark.parametrize("name", ["Proxy", "VaultProxy"])
def test_every_returned_fact_is_a_function_of_that_contract(name):
    """Guards the prefix filter against being replaced by something looser."""
    for key in _result().for_contract(name):
        assert "." in key and key.split(".", 1)[1]
