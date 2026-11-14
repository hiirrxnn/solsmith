"""The lock-out probe, and the three fixes landed alongside it.

Found rehearsing the demo, 2026-09-28: the model's Vault `withdraw()` repair added
`require(msg.sender == factory)`, locking every depositor out, and the oracle accepted it.
CONDITIONAL's benign relation only forbids a patch *accepting* what the original refused,
so refusing everyone passed it; and a lock-out stops the attacker too, so the adversarial
half passed as well. These tests pin the probe that closes that, and its licence: an
ordinary caller may be refused only where serving it was itself the vulnerability.

The end-to-end check -- the real Vault, real forge, the lock-out refused and the clean
reorder still accepted -- needs a toolchain and is in docs/EXPERIMENTS.md; what is pinned
here is the shape of the generated Solidity and of the verdict, which is where each
earlier defect in this file's subject lived.
"""
from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from solsmith.verify import harness_gen as hg
from solsmith.verify.equivalence import (
    EquivalenceMode,
    EquivalenceReport,
    EquivalenceVerifier,
    Outcome,
    Tier,
    TierResult,
)
from solsmith.verify.forge import ForgeRunner

C, S = EquivalenceMode.CONDITIONAL, EquivalenceMode.STRICT


def _ep(name, params=(), payable=False, view=False):
    types = [t for t, _ in params]
    return hg.Entrypoint(name=name, sig=f"{name}({','.join(types)})", params=list(params),
                         is_payable=payable, is_view=view)


VAULT = [_ep("deposit", payable=True), _ep("withdraw"), _ep("ratio", [("uint256", "x")],
                                                            view=True)]


# ------------------------------------------------------------------ the generated tests

def test_conditional_gets_one_lockout_test_per_entrypoint_and_strict_none():
    cond = hg.render_diff_tests(VAULT, C)
    for e in VAULT:
        assert f"function testDiffLockout_{e.name}()" in cond
    assert cond.count("function _privilegedEffect(") == 1
    assert "testDiffLockout_" not in hg.render_diff_tests(VAULT, S)


def test_the_probe_is_named_so_the_verifier_counts_it_as_benign():
    # `_fuzz` reads every failing `testDiff*` as a benign-half violation; a different
    # prefix would be generated, run, fail, and be ignored.
    assert "function testDiffLockout_" in hg.render_lockout_tests(VAULT)


def test_overloads_do_not_produce_two_identical_definitions():
    eps = [_ep("transfer", [("address", "to")]), _ep("transfer", [("address", "to"),
                                                                  ("uint256", "v")])]
    out = hg.render_lockout_tests(eps)
    assert "function testDiffLockout_transfer()" in out
    assert "function testDiffLockout_transfer_1()" in out


def test_the_patch_must_serve_what_the_original_served():
    out = hg.render_lockout_tests([_ep("withdraw")])
    assert "if (!okA ||" in out
    assert 'assertTrue(okB, "repair locked an honest caller out")' in out


def test_the_stake_discounts_the_seeded_deposits():
    """Without it Vault's own-money withdrawal reads as 'paid out more than it put in'
    and licenses the very lock-out the probe was written for."""
    out = hg.render_lockout_tests(VAULT)
    assert f"{hg.SEED_AMOUNT_ETHER} ether)" in out           # one payable no-arg seed
    two = hg.render_lockout_tests(VAULT + [_ep("fund", payable=True)])
    assert f"{2 * hg.SEED_AMOUNT_ETHER} ether)" in two
    # A payable function taking arguments is not seeded, so it adds no stake.
    assert f"{hg.SEED_AMOUNT_ETHER} ether)" in hg.render_lockout_tests(
        VAULT + [_ep("buy", [("uint256", "n")], payable=True)])


def test_seed_amount_matches_what_render_seed_calls_actually_sends():
    seeds = hg.render_seed_calls([_ep("deposit", payable=True)])
    assert f"{{value: {hg.SEED_AMOUNT_ETHER} ether, gas: CALL_GAS}}" in seeds


def test_ordinary_arguments_are_small_and_about_the_caller():
    out = hg.render_lockout_tests([_ep("changeOwner", [("address", "o")]),
                                   _ep("set", [("uint256", "n"), ("bool", "b")]),
                                   _ep("many", [("uint256[]", "xs"), ("bytes", "d")])])
    assert '"changeOwner(address)", BENIGN)' in out
    assert '"set(uint256,bool)", 1, true)' in out
    assert '"many(uint256[],bytes)", new uint256[](0), hex"")' in out


def test_payable_entrypoints_are_called_with_value():
    out = hg.render_lockout_tests([_ep("deposit", payable=True), _ep("withdraw")])
    assert ("call{value: 1 ether, gas: CALL_GAS}(\n"
            "            abi.encodeWithSignature(\"deposit()\"") in out
    assert "call{value: 0, gas: CALL_GAS}(\n            abi.encodeWithSignature(\"withdraw()\"" in out


def test_the_licence_checks_all_four_privileged_effects():
    helper = hg._LOCKOUT_HELPER
    assert "t.code.length == 0" in helper                     # destroyed
    assert "t.balance == 0" in helper                         # emptied
    assert "balanceBefore + stake" in helper                  # paid out more than put in
    assert "now_ == me && slotsBefore[i] != me" in helper           # took a role


def test_no_entrypoints_means_no_helper_either():
    assert hg.render_lockout_tests([]) == ""


# ------------------------------------------------------------------ the verdict

def _verifier_with(results: dict, tmp_path, monkeypatch) -> TierResult:
    out = json.dumps({"H": {"test_results": results}})
    monkeypatch.setattr(subprocess, "run",
                        lambda *a, **k: SimpleNamespace(stdout=out, stderr="", returncode=1))
    return EquivalenceVerifier(tmp_path)._fuzz(tmp_path / "H.t.sol", C, None)


def test_a_failed_lockout_test_is_a_labelled_benign_violation(tmp_path, monkeypatch):
    r = _verifier_with({"testDiff_withdraw(uint256)": {"status": "Success"},
                        "testDiffLockout_withdraw()": {"status": "Failure",
                                                       "reason": "locked out"},
                        "testAdv_withdraw()": {"status": "Success"}}, tmp_path, monkeypatch)
    assert r.outcome is Outcome.VIOLATED
    assert r.counterexample["locked_out"] is True
    assert r.detail == "honest caller locked out"


def test_any_lockout_labels_the_round_whatever_order_failures_are_read(tmp_path,
                                                                       monkeypatch):
    r = _verifier_with({"testDiffLockout_withdraw()": {"status": "Failure"},
                        "testDiff_withdraw()": {"status": "Failure"}}, tmp_path, monkeypatch)
    assert r.counterexample["locked_out"] is True


def test_an_ordinary_benign_divergence_is_not_called_a_lockout(tmp_path, monkeypatch):
    r = _verifier_with({"testDiff_withdraw()": {"status": "Failure"},
                        "testDiffLockout_withdraw()": {"status": "Success"}},
                       tmp_path, monkeypatch)
    assert r.outcome is Outcome.VIOLATED
    assert r.counterexample["locked_out"] is False


def test_the_summary_carries_the_label_and_the_corpus_runner_buckets_it():
    from scripts.run_corpus import _bucket

    rep = EquivalenceReport(mode=C, locked_out=True)
    rep.tiers.append(TierResult(Tier.T2_FUZZ, Outcome.VIOLATED))
    reason = f"equivalence not established: {rep.summary()}"
    assert "locked_out=True" in reason
    assert _bucket(reason) == "equivalence: honest caller locked out"
    plain = EquivalenceReport(mode=C)
    plain.tiers.append(TierResult(Tier.T2_FUZZ, Outcome.VIOLATED))
    assert _bucket(f"equivalence not established: {plain.summary()}") == \
        "equivalence: benign divergence"


# ------------------------------------------------------------------ forge build

def _runner_returning(stdout: str, rc: int = 0) -> ForgeRunner:
    r = ForgeRunner.__new__(ForgeRunner)
    r._run = lambda argv: SimpleNamespace(stdout=stdout, stderr="", returncode=rc)
    return r


def test_build_reads_errors_from_the_json_not_the_exit_code():
    """forge 1.x exits 0 on a compile error; checked on a deliberate syntax error."""
    out = json.dumps({"errors": [{"severity": "error", "type": "ParserError",
                                  "formattedMessage": "ParserError: Expected primary"}]})
    ok, errs = _runner_returning(out, rc=0).build()
    assert not ok and "ParserError" in errs[0]


def test_warnings_alone_still_compile():
    out = json.dumps({"errors": [{"severity": "warning", "message": "SPDX"}]})
    assert _runner_returning(out, rc=0).build() == (True, [])


def test_non_json_output_falls_back_to_the_exit_code():
    assert _runner_returning("garbage", rc=0).build() == (True, [])
    ok, _ = _runner_returning("Error (1234): boom", rc=1).build()
    assert not ok


# ------------------------------------------------------------------ LLM timeout

def test_the_llm_client_is_built_with_an_explicit_timeout(monkeypatch):
    from solsmith.agents import patcher as pm
    from solsmith.config import CONFIG

    seen = {}

    class FakeOpenAI:
        def __init__(self, **kw):
            seen.update(kw)

    monkeypatch.setattr(pm, "OpenAI", FakeOpenAI)
    original = CONFIG.llm.api_key
    object.__setattr__(CONFIG.llm, "api_key", original or "test-key")
    try:
        pm.PatcherAgent()
    finally:
        object.__setattr__(CONFIG.llm, "api_key", original)
    assert seen.get("timeout") == CONFIG.llm.timeout_s


# ------------------------------------------------------------------ baseline must build

def test_a_baseline_that_does_not_compile_stops_the_contract(monkeypatch, toolchain):
    """Found 2026-10-05: once `build` read compile errors from the JSON, a gas probe that
    does not compile no longer stopped the contract at the baseline. Every round's build
    then failed on *our* file, each was filed "patched contract does not compile", and
    each recorded a failure against the plan's patterns -- 19 false rounds on two SmartBugs
    contracts, and 9 repairs lost in the feedback sweep when spank_chain's failures
    tripped `vuln.cei_reorder`'s blacklist."""
    import pytest

    from solsmith import optimise as opt
    from solsmith.verify.forge import ForgeFeedback, ForgeRunner

    monkeypatch.setattr(ForgeRunner, "build", lambda self: (True, []))
    monkeypatch.setattr(ForgeRunner, "measure",
                        lambda self, contract=None, stop_on_failure=False: ForgeFeedback(
                            compiled=False, compile_errors=["ParserError: in the gas probe"]))
    recorded = []
    monkeypatch.setattr(opt, "_record_failure", lambda *a, **k: recorded.append(a))
    with pytest.raises(RuntimeError, match="generated gas probe failed to build"):
        opt.optimise("fixtures/Vault.sol", patcher_kind="deterministic")
    assert recorded == [], "no pattern may be blamed for a project that never built"


def test_a_parameter_named_like_a_harness_variable_cannot_shadow_it():
    """`Caller.callAddress(address a)` made the benign test call the fuzzed address in
    place of deployment `a`; `uint c` made a gas probe unbuildable."""
    ep = _ep("callAddress", [("address", "a")])
    assert ep.decl == "address p_a"
    assert ep.call_args == ", p_a"
    rendered = hg.render_diff_tests([ep], C)
    assert "address(a).call{gas: CALL_GAS}(" in rendered and "address p_a" in rendered
    assert ep.params == [("address", "a")], "actor heuristics still read the real name"


def test_a_harness_failure_is_not_filed_as_the_contract_not_compiling():
    """The corpus runner files any error containing 'does not compile' at stage `parsed`
    -- the contract's own fault. A broken generated probe is ours, not the corpus's."""
    import inspect

    from solsmith import optimise as opt
    src = inspect.getsource(opt.optimise)
    i = src.index("if not baseline.compiled")
    assert "does not compile" not in src[i:i + 700].split("raise RuntimeError(", 1)[1][:200]


def test_unreadable_forge_output_is_retried_before_it_is_called_inconclusive(tmp_path, monkeypatch):
    """One flaky run under load used to file a correct repair as inconclusive."""
    good = json.dumps({"H": {"test_results": {"testDiff_f()": {"status": "Success"}}}})
    outputs = iter(["forge crashed mid-run", good])
    calls = []

    def fake_run(*a, **k):
        calls.append(1)
        return SimpleNamespace(stdout=next(outputs), stderr="", returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    r = EquivalenceVerifier(tmp_path)._fuzz(tmp_path / "H.t.sol", C, None)
    assert len(calls) == 2
    assert r.outcome is not Outcome.INCONCLUSIVE


def test_output_unreadable_twice_is_inconclusive_not_a_verdict(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run",
                        lambda *a, **k: SimpleNamespace(stdout="not json", stderr="boom",
                                                        returncode=1))
    r = EquivalenceVerifier(tmp_path)._fuzz(tmp_path / "H.t.sol", C, None)
    assert r.outcome is Outcome.INCONCLUSIVE


def test_every_differential_call_gets_the_same_gas_and_not_all_of_it():
    """Forwarding all gas let a precompile that burns it starve the test itself.

    `proxy(0x0C, data)` calls a BLS precompile, which consumes everything it is given on
    malformed input; under a 30M block the test then ran out of gas and was read as a
    benign divergence. Each call now gets `CALL_GAS`, identically for both contracts.
    """
    for mode in (S, C):
        out = hg.render_diff_tests(VAULT, mode).split("function testDiffLockout_")[0]
        assert out.count("gas: CALL_GAS}(") == 2 * len(VAULT)
    assert hg.render_lockout_tests(VAULT).count("gas: CALL_GAS}") == 2 * len(VAULT)


def test_a_delegatecall_into_the_callers_address_licenses_the_refusal():
    """`Proxy.forward` writes nothing itself; an owner check on it read as a lock-out."""
    out = hg.render_lockout_tests([_ep("forward", [("address", "callee"), ("bytes", "d")])])
    assert "vm.startStateDiffRecording();" in out
    assert "bool delegated = _delegatedToCaller(vm.stopAndReturnStateDiff());" in out
    assert "acc[i].kind == VmSafe.AccountAccessKind.DelegateCall" in out
    assert "acc[i].account == BENIGN" in out


def test_a_wrapped_storage_word_licenses_the_refusal():
    """`PopBonusCode()` on an empty array underflows its length: the call is the bug."""
    out = hg.render_lockout_tests([_ep("PopBonusCode")])
    assert "uint256(slotsBefore[i]) < 2**128 && uint256(now_) >= 2**255" in out


def test_the_actors_can_show_a_takeover_by_delegatecall_and_an_underflow_by_wrap():
    assert "_markIfDelegated()" in hg.ACCESS_CONTROL_ATTACKER
    assert "_slot(t, MARKER_SLOT) == MARKER" in hg.ACCESS_CONTROL_ATTACKER
    assert "address internal immutable SELF = address(this);" in hg.ACCESS_CONTROL_ATTACKER
    arith = hg.ARITHMETIC_ATTACKER
    assert arith.index("if (_wrapsWithoutTrace(t)) return true;") < arith.index("_probe(t)")


def test_the_stale_blockhash_pattern_has_an_actor_that_locks_in_zero_and_waits():
    assert hg.ATTACKER_BY_PATTERN["vuln.blockhash_window"] == (hg.STALE_BLOCKHASH_ATTACKER,)
    assert "bytes32(0)" in hg.STALE_BLOCKHASH_ATTACKER
    assert "_roll(block.number + 300);" in hg.STALE_BLOCKHASH_ATTACKER
    lock = hg.discover_lock([_ep("lockInGuess", [("bytes32", "hash")], payable=True),
                             _ep("settle")])
    assert lock is not None and lock.sig == "lockInGuess(bytes32)"


def test_the_blocking_payee_actor_judges_by_contrast_and_outbids_honestly():
    assert hg.ATTACKER_BY_PATTERN["vuln.pull_over_push"] == (hg.BLOCKING_PAYEE_ATTACKER,)
    a = hg.BLOCKING_PAYEE_ATTACKER
    assert "return accepting & ~refusing != 0;" in a
    assert "stake * 2" in a and "25 ether" in a


def test_differential_tests_cover_the_originals_entrypoints_not_the_patchs(tmp_path):
    """A function a repair adds is out of scope; one it removes is still called."""
    from slither import Slither

    from solsmith.doctor import require_toolchain
    from solsmith.kg.schema import EquivalenceMode

    try:
        require_toolchain()
    except RuntimeError as exc:
        pytest.skip(str(exc))
    orig = ("// SPDX-License-Identifier: MIT\npragma solidity ^0.8.20;\n"
            "contract C { uint256 x; function set(uint256 v) public { x = v; }\n"
            "  function gone() public { x = 0; } }\n")
    patched = ("// SPDX-License-Identifier: MIT\npragma solidity ^0.8.20;\n"
               "contract C { uint256 x; function set(uint256 v) public { x = v; }\n"
               "  function added() public { x = 1; } }\n")
    p = tmp_path / "C.sol"
    p.write_text(patched)
    target = next(c for c in Slither(str(p)).contracts if c.name == "C")
    harness = hg.synthesise(tmp_path / "h", "C", EquivalenceMode.STRICT, orig, patched, target)
    text = harness.read_text()
    assert "testDiff_set(" in text and "testDiff_gone(" in text
    assert "testDiff_added(" not in text
