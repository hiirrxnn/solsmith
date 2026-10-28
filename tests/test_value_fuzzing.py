"""Tier 2 compares what a payable function does when it is paid.

Every differential call sent no ether, so for a payable function only its `msg.value == 0`
behaviour was ever compared. Found 2026-10-28 when tier 3 -- whose symbolic twin took a
value -- refuted a round tier 2 had accepted: `smart_billions`'s gas-only rewrite of
`playSystem` cached `hashNext` above the branch that advances it, so every paying bet was
recorded against, and returned, the stale value (103 against 0 on a 0.1-ether bet,
replayed on forge). The branch opens only when `msg.value > 0`. 37 of the rule library's
accepted rounds and 45 of the model's targeted a payable function.
"""
from __future__ import annotations

import shutil

import pytest

from solsmith.verify import harness_gen as hg
from solsmith.verify.equivalence import (
    ComparisonPolicy,
    EquivalenceMode,
    EquivalenceVerifier,
    Outcome,
)

C, S = EquivalenceMode.CONDITIONAL, EquivalenceMode.STRICT


def _ep(name, params=(), payable=False):
    types = [t for t, _ in params]
    return hg.Entrypoint(name=name, sig=f"{name}({','.join(types)})", params=list(params),
                         is_payable=payable)


@pytest.mark.parametrize("mode", [S, C])
def test_a_payable_entrypoint_is_called_with_a_fuzzed_value(mode):
    out = hg.render_diff_tests([_ep("bet", [("uint256", "h")], payable=True)], mode)
    diff = out.split("function testDiffLockout_")[0]
    assert "function testDiff_bet(uint256 p_h, uint256 sx_value) public" in diff
    assert diff.count("call{value: sx_value, gas: CALL_GAS}(") == 2
    assert f"sx_value = bound(sx_value, 0, {hg.DIFF_VALUE_MAX_ETHER} ether);" in diff


def test_both_calls_see_the_same_caller_balance():
    diff = hg.render_diff_tests([_ep("deposit", payable=True)], S)
    assert diff.count("vm.deal(BENIGN, 100 ether);") == 2
    assert diff.index("vm.deal(BENIGN, 100 ether);", diff.index("logsA")) \
        < diff.index("address(b).call")


def test_a_non_payable_entrypoint_is_unchanged():
    diff = hg.render_diff_tests([_ep("withdraw")], S)
    assert "function testDiff_withdraw() public" in diff
    assert "sx_value" not in diff and diff.count("call{gas: CALL_GAS}(") == 2


# ------------------------------------------------------------------ end to end, on forge

ORIGINAL = """// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.20;
contract Bets {
    uint256 public next;
    mapping(address => uint256) public at;
    function bet(uint256 guess) public payable returns (uint256) {
        if (msg.value > 0 && guess != 0) {
            if (next < block.number + 3) { next = block.number + 3; }
            at[msg.sender] = next;
        }
        return next;
    }
}
"""
# The shape of the rule library's rewrite of `playSystem`: a read hoisted above the write.
# `bet` takes an argument, as `playSystem` does, so the setUp workload -- which pays into
# payable *no-argument* functions -- does not advance `next` first and mask the stale read.
STALE = ORIGINAL.replace(
    "returns (uint256) {\n", "returns (uint256) {\n        uint256 _next = next;\n").replace(
    "if (next < block.number", "if (_next < block.number").replace(
    "at[msg.sender] = next;", "at[msg.sender] = _next;").replace(
    "return next;", "return _next;")


def test_tier_two_refutes_a_cache_that_goes_stale_only_when_paid(tmp_path):
    if shutil.which("forge") is None:
        pytest.skip("forge not installed")
    from slither import Slither

    from solsmith.scaffold import make_project

    assert STALE != ORIGINAL and STALE.count("_next") == 4
    root = make_project(tmp_path / "p", ORIGINAL, "Bets.sol")
    try:
        bets = next(c for c in Slither(str(root / "src" / "Bets.sol")).contracts
                    if c.name == "Bets")
    except Exception as exc:                                     # noqa: BLE001
        pytest.skip(f"slither could not compile the fixture: {exc}")
    harness = hg.synthesise(root / "test" / "solsmith", "Bets", S, ORIGINAL, STALE,
                            bets, [])
    r = EquivalenceVerifier(root, fuzz_runs=256)._fuzz(
        harness.relative_to(root), S, ComparisonPolicy())
    assert r.outcome is Outcome.VIOLATED, r.detail
