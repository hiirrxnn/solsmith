"""Tier 3 on the corpus: the twins the legacy harness never carried, and what a proof is.

Until 2026-10-28 no round on the SmartBugs corpus had concluded at tier 3, and the
explanation on record was the admission gate -- `symbolic_eligible` turns away loops and
external calls. Measured, the gate admitted 10 of the rule library's 12 accepted gas-only
rounds. The cause was that `_BYTECODE_STRICT`, the template for the 142 of 143 corpus files
too old for forge-std, had no slot for the symbolic twins: halmos found no `check_*`
function and reported "no tests", which is INCONCLUSIVE, on every round it was asked.

Wiring them in exposed the second problem. The twins ran from one concrete state as the
harness itself, and on `timelock` halmos proved `withdraw()` never succeeds there -- so the
"proof" compared two reverts, while the gas rewrite sat on the success path. The twins now
take a symbolic caller, clock and block, and each carries a reachability check; a proof
counts only if the round's function can succeed in the original.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from solsmith.verify import harness_gen as hg
from solsmith.verify.equivalence import (
    ComparisonPolicy,
    EquivalenceMode,
    EquivalenceVerifier,
    Outcome,
    SymbolicResult,
    Tier,
    TierResult,
    halmos_results,
    judge_symbolic,
)

C, S = EquivalenceMode.CONDITIONAL, EquivalenceMode.STRICT


def _ep(name, params=(), payable=False):
    types = [t for t, _ in params]
    return hg.Entrypoint(name=name, sig=f"{name}({','.join(types)})", params=list(params),
                         is_payable=payable)


# ------------------------------------------------------------------ the harness

def test_every_strict_template_has_a_slot_for_the_twins():
    """The defect itself: a template that cannot carry the twins renders none, and halmos
    reports that as "no tests" -- indistinguishable, in the report, from a solver that
    gave up."""
    for name in ("_STRICT_TEMPLATE", "_BYTECODE_STRICT"):
        assert "{check_tests}" in getattr(hg, name), name


def test_the_legacy_strict_harness_carries_the_twins(tmp_path):
    from slither import Slither

    from solsmith.kg.corpus import solc_for_pragma

    legacy = ("pragma solidity ^0.4.24;\ncontract Bank {\n"
              "    mapping(address => uint) public bal;\n"
              "    function deposit() public payable { bal[msg.sender] += msg.value; }\n"
              "    function take(uint v) public { require(bal[msg.sender] >= v);"
              " bal[msg.sender] -= v; msg.sender.transfer(v); }\n}\n")
    solc = solc_for_pragma(legacy)
    if solc is None:
        pytest.skip("no 0.4.x compiler installed")
    src = tmp_path / "Bank.sol"
    src.write_text(legacy)
    bank = next(c for c in Slither(str(src), solc=str(solc)).contracts if c.name == "Bank")

    strict = hg.synthesise(tmp_path / "s", "Bank", S, legacy, legacy, bank, []).read_text()
    assert "ORIG_CODE" in strict                       # the legacy path, not the typed one
    diff, check = strict.split("\ncontract SolSmithBankDiffCheck is Test")
    for fn in ("deposit", "take"):
        assert f"function check_Diff_{fn}(" in check
        assert f"function check_Unreachable_{fn}(" in check
        assert f"function testDiff_{fn}(" in diff
    _assert_twins_stand_apart(diff, check)

    cond = hg.synthesise(tmp_path / "c", "Bank", C, legacy, legacy, bank,
                         [{"detector": "reentrancy-eth", "fn": "take"}]).read_text()
    assert "check_" not in cond


def _assert_twins_stand_apart(diff: str, check: str):
    """forge deploys every contract with a `test*` function. The twins in the differential
    contract doubled it -- `smart_billions` to 231,835 bytes, past the 30M deployment limit
    -- and a harness that cannot be deployed runs no test at all."""
    assert "function check_" not in diff
    assert "function test" not in check
    assert "function setUp() public" in check          # the same state as the fuzzer's


def test_the_typed_strict_harness_keeps_its_twins_in_their_own_contract():
    from solsmith.verify.harness_gen import generate

    src = generate("H", S, "V", "V", "./o/V.sol", "./p/V.sol",
                   [_ep("deposit", payable=True), _ep("withdraw")])
    diff, check = src.split("\ncontract HCheck is Test")
    assert src.count("import ") == 4                   # one header, not two
    _assert_twins_stand_apart(diff, check)
    assert "_assertStorageEq" not in check            # the twins compare no storage


def test_halmos_is_pointed_at_the_twins_by_exact_name(monkeypatch, tmp_path):
    import subprocess

    seen = {}
    monkeypatch.setattr(subprocess, "run", lambda argv, **k: seen.update(argv=argv)
                        or SimpleNamespace(stdout="", stderr="", returncode=0))
    EquivalenceVerifier(tmp_path)._symbolic_halmos(tmp_path / "SolSmithXDiff.t.sol", "f")
    argv = seen["argv"]
    assert argv[argv.index("--match-contract") + 1] == "^SolSmithXDiffCheck$"


def test_the_twin_runs_from_a_symbolic_caller_clock_and_block():
    out = hg.render_check_tests([_ep("withdraw")])
    assert "function check_Diff_withdraw(address sx_caller, uint256 sx_time, " \
           "uint256 sx_block) public" in out
    assert out.count("vm.prank(sx_caller);") == 3     # both twin calls and the reach call
    assert "vm.warp(sx_time);" in out and "vm.roll(sx_block);" in out
    assert "sx_caller != address(a) && sx_caller != address(b)" in out


def test_a_payable_twin_sends_the_same_symbolic_value_to_both():
    out = hg.render_check_tests([_ep("deposit", payable=True)])
    twin = out.split("function check_Unreachable_")[0]
    assert "uint256 sx_value" in twin
    assert twin.count("call{value: sx_value}(") == 2
    # Dealt before each call: the first one spends the caller's balance.
    assert twin.count("vm.deal(sx_caller, sx_value);") == 2


def test_arguments_follow_the_environment_and_keep_their_names():
    out = hg.render_check_tests([_ep("set", [("uint256", "v")])])
    assert "uint256 sx_block, uint256 p_v) public" in out
    assert 'abi.encodeWithSignature("set(uint256)", p_v)' in out


def test_the_reach_check_asserts_the_original_never_succeeds():
    out = hg.render_check_tests([_ep("withdraw")])
    reach = out.split("function check_Unreachable_withdraw(")[1]
    assert "address(a).call(" in reach and "address(b).call(" not in reach
    assert "assertFalse(okA);" in reach


def test_the_twin_still_honours_the_policy():
    out = hg.render_check_tests([_ep("f")],
                                ComparisonPolicy.for_plan(["gas.bitmap_role_packing"]))
    assert "keccak256(retA)" not in out


# ------------------------------------------------------------------ reading halmos

# Recorded from halmos 0.3.3 on `timelock`'s accepted gas-only round, colour codes and all.
TIMELOCK = """\
Running 6 tests for test/solsmith/SolSmithTimeLockDiff.t.sol:SolSmithTimeLockDiff
\x1b[32m[PASS]\x1b[0m check_Diff_deposit(address,uint256,uint256,uint256) (paths: 3, time: 0.08s, bounds: [])
\x1b[32m[PASS]\x1b[0m check_Diff_increaseLockTime(address,uint256,uint256,uint256) (paths: 3, time: 0.06s, bounds: [])
\x1b[32m[PASS]\x1b[0m check_Diff_withdraw(address,uint256,uint256) (paths: 5, time: 0.11s, bounds: [])
\x1b[31mCounterexample: \x1b[0m
    p_sx_caller_address_67a4521_00 = 0xb0b
\x1b[31m[FAIL]\x1b[0m check_Unreachable_deposit(address,uint256,uint256,uint256) (paths: 5, time: 0.09s, bounds: [])
\x1b[31mCounterexample: \x1b[0m
    p_sx_caller_address_67a4521_00 = 0xb0b
\x1b[31m[FAIL]\x1b[0m check_Unreachable_increaseLockTime(address,uint256,uint256,uint256) (paths: 5, time: 0.09s, bounds: [])
\x1b[31mCounterexample: \x1b[0m
    p_sx_caller_address_67a4521_00 = 0xb0b
    p_sx_time_uint256_25906de_00 = 0x70000000
\x1b[31m[FAIL]\x1b[0m check_Unreachable_withdraw(address,uint256,uint256) (paths: 6, time: 0.12s, bounds: [])
Symbolic test result: 3 passed; 3 failed; time: 0.67s
"""


def _parse(text):
    import re
    return halmos_results(re.sub(r"\x1b\[[0-9;]*m", "", text))


def test_verdicts_are_read_per_function_with_their_counterexamples():
    rs = {r.name: r for r in _parse(TIMELOCK)}
    assert rs["check_Diff_withdraw"].status == "PASS"
    assert rs["check_Unreachable_withdraw"].status == "FAIL"
    assert "0x70000000" in rs["check_Unreachable_withdraw"].counterexample
    assert not any(r.bounded for r in rs.values())


def test_timelock_holds_and_says_what_was_proved():
    """The summary line says 3 failed. Read that way -- as the parser did -- the three
    reachability witnesses would have refuted a correct rewrite."""
    outcome, detail = judge_symbolic(_parse(TIMELOCK), "withdraw")
    assert outcome is Outcome.HOLDS
    assert "3 of 3" in detail and "withdraw() reachable" in detail


def _r(name, status, bounded=False):
    return SymbolicResult(name=name, status=status, bounded=bounded)


def test_a_refuted_twin_is_a_violation():
    outcome, detail = judge_symbolic([_r("check_Diff_withdraw", "FAIL"),
                                      _r("check_Unreachable_withdraw", "FAIL")], "withdraw")
    assert outcome is Outcome.VIOLATED and "check_Diff_withdraw" in detail


def test_a_proof_about_two_reverts_is_not_a_proof():
    outcome, detail = judge_symbolic([_r("check_Diff_withdraw", "PASS"),
                                      _r("check_Unreachable_withdraw", "PASS")], "withdraw")
    assert outcome is Outcome.INCONCLUSIVE and detail.startswith("vacuous")


def test_another_function_being_reachable_does_not_rescue_the_target():
    outcome, _ = judge_symbolic([_r("check_Diff_withdraw", "PASS"),
                                 _r("check_Unreachable_withdraw", "PASS"),
                                 _r("check_Diff_deposit", "PASS"),
                                 _r("check_Unreachable_deposit", "FAIL")], "withdraw")
    assert outcome is Outcome.INCONCLUSIVE


def test_a_loop_cut_at_the_bound_is_not_a_proof_of_the_target():
    outcome, detail = judge_symbolic([_r("check_Diff_f", "PASS", bounded=True),
                                      _r("check_Unreachable_f", "FAIL")], "f")
    assert outcome is Outcome.INCONCLUSIVE and "loop bound" in detail


def test_another_function_timing_out_is_reported_not_counted():
    outcome, detail = judge_symbolic([_r("check_Diff_f", "PASS"),
                                      _r("check_Unreachable_f", "FAIL"),
                                      _r("check_Diff_g", "TIMEOUT")], "f")
    assert outcome is Outcome.HOLDS and "check_Diff_g" in detail


def test_a_contract_scope_round_needs_every_twin_proved():
    rs = [_r("check_Diff_f", "PASS"), _r("check_Unreachable_f", "FAIL"),
          _r("check_Diff_g", "TIMEOUT")]
    assert judge_symbolic(rs, None)[0] is Outcome.INCONCLUSIVE
    assert judge_symbolic(rs[:2], None)[0] is Outcome.HOLDS


def test_no_twins_is_inconclusive():
    assert judge_symbolic([], "f") == (Outcome.INCONCLUSIVE, "no symbolic obligations found")


def test_another_functions_refuted_twin_is_reported_not_counted():
    """`Splitter.newPuppet()` returns the contract it creates, whose address follows its
    creator's, so its twin fails for the owner whatever the round changed. It refuted a
    `withdraw()` rewrite caching `owner`, whose own twin halmos proves."""
    outcome, detail = judge_symbolic([_r("check_Diff_withdraw", "PASS"),
                                      _r("check_Unreachable_withdraw", "FAIL"),
                                      _r("check_Diff_newPuppet", "FAIL"),
                                      _r("check_Unreachable_newPuppet", "FAIL")], "withdraw")
    assert outcome is Outcome.HOLDS and "check_Diff_newPuppet (refuted)" in detail


def test_a_contract_scope_round_is_refuted_by_any_twin():
    rs = [_r("check_Diff_f", "PASS"), _r("check_Unreachable_f", "FAIL"),
          _r("check_Diff_g", "FAIL")]
    assert judge_symbolic(rs, None)[0] is Outcome.VIOLATED


# ------------------------------------------------------------------ the verdict

def _verify(monkeypatch, tmp_path, mode, t2, t3):
    v = EquivalenceVerifier(tmp_path)
    calls = []
    monkeypatch.setattr(v, "_fuzz", lambda *a, **k: TierResult(Tier.T2_FUZZ, t2))
    monkeypatch.setattr(v, "_symbolic_halmos",
                        lambda *a, **k: calls.append(a) or TierResult(Tier.T3_SYMBOLIC, t3))
    report = v.verify(mode, tmp_path / "H.t.sol", ComparisonPolicy(),
                      symbolic_eligible=True, target="f")
    return report, calls


def test_tier_three_never_stands_in_for_tier_two(monkeypatch, tmp_path):
    """It used to set `benign_equivalent` itself, on an obligation that compares neither
    storage nor events, whenever tier 2 came back unreadable."""
    report, calls = _verify(monkeypatch, tmp_path, S, Outcome.INCONCLUSIVE, Outcome.HOLDS)
    assert calls == [] and not report.verified


def test_tier_three_strengthens_a_tier_two_that_held(monkeypatch, tmp_path):
    report, calls = _verify(monkeypatch, tmp_path, S, Outcome.HOLDS, Outcome.HOLDS)
    assert calls and report.verified
    assert report.strongest_conclusive is Tier.T3_SYMBOLIC


def test_tier_three_can_refute_what_tier_two_sampled(monkeypatch, tmp_path):
    report, _ = _verify(monkeypatch, tmp_path, S, Outcome.HOLDS, Outcome.VIOLATED)
    assert not report.verified and report.verdict == "refuted"


def test_an_inconclusive_tier_three_leaves_tier_two_standing(monkeypatch, tmp_path):
    report, _ = _verify(monkeypatch, tmp_path, S, Outcome.HOLDS, Outcome.INCONCLUSIVE)
    assert report.verified and report.strongest_conclusive is Tier.T2_FUZZ


def test_conditional_rounds_do_not_run_halmos(monkeypatch, tmp_path):
    """Their harness has no `check_*` function; halmos rebuilt the project to say so."""
    _, calls = _verify(monkeypatch, tmp_path, C, Outcome.HOLDS, Outcome.HOLDS)
    assert calls == []


def test_the_target_reaches_halmos(monkeypatch, tmp_path):
    v = EquivalenceVerifier(tmp_path)
    seen = {}
    monkeypatch.setattr(v, "_fuzz", lambda *a, **k: TierResult(Tier.T2_FUZZ, Outcome.HOLDS))
    monkeypatch.setattr(v, "_symbolic_halmos",
                        lambda h, target=None: seen.update(target=target)
                        or TierResult(Tier.T3_SYMBOLIC, Outcome.HOLDS))
    v.verify(S, tmp_path / "H.t.sol", ComparisonPolicy(), symbolic_eligible=True,
             target="withdraw")
    assert seen == {"target": "withdraw"}


def test_halmos_output_is_judged_per_function_end_to_end(monkeypatch, tmp_path):
    import subprocess

    monkeypatch.setattr(subprocess, "run",
                        lambda *a, **k: SimpleNamespace(stdout=TIMELOCK, stderr="",
                                                        returncode=1))
    r = EquivalenceVerifier(tmp_path)._symbolic_halmos(tmp_path / "H.t.sol", "withdraw")
    assert r.outcome is Outcome.HOLDS


SPLITTER = """Counterexample: \n    p_sx_caller_address_91866b3_00 = 0x7fa9385be102ac3eac297483dd6233d62b3e1496
[FAIL] check_Diff_newPuppet(address,uint256,uint256) (paths: 4, time: 0.30s, bounds: [])
[PASS] check_Diff_withdraw(address,uint256,uint256) (paths: 3, time: 0.21s, bounds: [])
Counterexample: \n    p_sx_caller_address_4a84936_00 = 0x7fa9385be102ac3eac297483dd6233d62b3e1496
[FAIL] check_Unreachable_withdraw(address,uint256,uint256) (paths: 4, time: 0.28s, bounds: [])
"""


def test_a_counterexample_outside_the_rounds_scope_is_not_attached(monkeypatch, tmp_path):
    import subprocess

    monkeypatch.setattr(subprocess, "run",
                        lambda *a, **k: SimpleNamespace(stdout=SPLITTER, stderr="",
                                                        returncode=1))
    r = EquivalenceVerifier(tmp_path)._symbolic_halmos(tmp_path / "H.t.sol", "withdraw")
    assert r.outcome is Outcome.HOLDS and r.counterexample is None
    assert "check_Diff_newPuppet (refuted)" in r.detail
