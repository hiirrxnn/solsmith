"""The user-facing path: a bare contract in, a verified contract out.

Every failure pinned here was silent -- the pipeline ran to completion and rejected
every round for a reason that looked plausible, which is the hardest kind of bug to
notice in a tool whose whole job is to sometimes say no.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.optimise import OptimiseReport, RoundOutcome, _contract_name, _function_source
from solsmith.scaffold import FOUNDRY_TOML, make_project
from solsmith.verify.harness_gen import (
    Entrypoint,
    discover_actor_signatures,
    gas_probe,
    select_attacker,
)


def _eps():
    return [Entrypoint(name="deposit", sig="deposit()", is_payable=True),
            Entrypoint(name="payout", sig="payout()"),
            Entrypoint(name="utilisation", sig="utilisation(uint256)",
                       params=[("uint256", "a0")], is_view=True)]


# ───────────────────────────────────────────── adversarial actor binding

def test_actor_signatures_come_from_the_contracts_own_abi():
    """Hardcoded `deposit()`/`withdraw()` work on a fixture written to match and fail
    silently on everyone else's code: the attacker's calls revert, no exploit is shown,
    and a correct repair is rejected as vacuous."""
    assert discover_actor_signatures(_eps()) == ("deposit()", "payout()")


def test_the_function_under_repair_wins_as_the_drain_target():
    """The hint names the function actually being repaired, so it should be driven."""
    _, drain = discover_actor_signatures(_eps(), drain_hint="utilisation(uint256)")
    assert drain == "utilisation(uint256)"


def test_a_hint_naming_no_real_entrypoint_is_ignored():
    """Returning the hint verbatim would point the actor at a function that does not
    exist, and every call it makes would revert."""
    _, drain = discover_actor_signatures(_eps(), drain_hint="somethingElse()")
    assert drain == "payout()"


def test_a_drain_taking_arguments_is_usable():
    """Restricting the actor to no-argument functions excludes most real vulnerable
    contracts: SmartBugs' SimpleDAO exposes donate(address) and withdraw(uint256)."""
    from solsmith.verify.harness_gen import attacker_payload, discover_actors

    eps = [Entrypoint(name="donate", sig="donate(address)",
                      params=[("address", "a0")], is_payable=True),
           Entrypoint(name="withdraw", sig="withdraw(uint256)",
                      params=[("uint256", "a0")])]
    fund, drain = discover_actors(eps, drain_hint="withdraw(uint256)")
    assert attacker_payload(fund, "deposit()") == (
        'abi.encodeWithSignature("donate(address)", address(this))')
    assert attacker_payload(drain, "withdraw()") == (
        'abi.encodeWithSignature("withdraw(uint256)", 1 ether)')


def test_the_exploit_oracle_is_economic_not_call_status():
    """"the re-entrant call returned without reverting" is wrong and quietly so: a
    guarded withdrawal whose balance check now fails does nothing, still returns true,
    and the loop rejects a correct repair for "remaining exploitable"."""
    from solsmith.verify.harness_gen import select_attacker

    src = select_attacker([{"detector": "reentrancy-eth"}])
    assert "address(this).balance > before" in src
    # the flag itself is gone; the word survives only in prose
    assert "succeeded = true" not in src
    assert "internal succeeded" not in src


def test_signatures_are_substituted_into_the_attacker():
    fund, drain = discover_actor_signatures(_eps())
    src = select_attacker([{"detector": "reentrancy-eth"}], fund, drain)
    assert "payout()" in src and "deposit()" in src
    assert "__DRAIN_SIG__" not in src and "__FUND_SIG__" not in src


def test_defaults_survive_a_contract_with_no_obvious_pair():
    fund, drain = discover_actor_signatures([])
    assert (fund, drain) == ("deposit()", "withdraw()")


# ───────────────────────────────────────────── gas probe

def test_gas_probe_covers_every_entrypoint():
    """`forge snapshot` reports gas per test, so a contract with no suite has no runtime
    gas column and every optimization is rejected for "no gas improvement"."""
    src = gas_probe("Treasury", _eps())
    for e in _eps():
        assert f"testGas_{e.name}" in src


def test_gas_probe_seeds_through_payable_entrypoints():
    src = gas_probe("Treasury", _eps())
    assert 'abi.encodeWithSignature("deposit()")' in src
    assert "20 ether" in src


def test_gas_probe_sends_value_only_to_payable_functions():
    src = gas_probe("Treasury", _eps())
    payout = src.split("testGas_payout")[1].split("}")[0]
    assert "value: 0" in payout


def test_gas_probe_is_not_excluded_from_snapshots():
    """It lives outside HARNESS_GLOB on purpose -- the differential harness must be
    excluded from gas measurement, and this must not be."""
    from solsmith.verify.forge import ForgeRunner
    assert not "test/solsmith_gas/x".startswith(ForgeRunner.HARNESS_GLOB.rstrip("*"))


# ───────────────────────────────────────────── scaffold

def test_scaffold_produces_a_compilable_layout(tmp_path):
    root = make_project(tmp_path / "p", "contract X {}", "X.sol")
    assert (root / "foundry.toml").read_text() == FOUNDRY_TOML
    assert (root / "src" / "X.sol").exists()
    assert (root / "lib" / "forge-std" / "src" / "Test.sol").exists()


# ───────────────────────────────────────────── report + parsing

def test_contract_name_is_read_from_the_source():
    assert _contract_name("// c\ncontract Treasury {", "fallback") == "Treasury"
    assert _contract_name("abstract contract Base {", "fallback") == "Base"
    assert _contract_name("library L {}", "fallback") == "fallback"


def test_function_source_slices_the_named_function():
    src = ("contract C {\n"
           "    function a() external {\n        x = 1;\n    }\n"
           "    function b() external {\n        y = 2;\n    }\n}")
    got = _function_source(src, "C.b()")
    assert got is not None and "y = 2" in got and "x = 1" not in got


def test_report_knows_whether_anything_changed():
    r = OptimiseReport(contract="C", original_source="a", final_source="a")
    assert not r.changed
    r.final_source = "b"
    assert r.changed


def test_report_counts_only_accepted_rounds():
    r = OptimiseReport(contract="C", original_source="a", final_source="b")
    r.rounds = [RoundOutcome("f()", ["p"], "STRICT", True),
                RoundOutcome("g()", ["q"], "STRICT", False, reason="no gas improvement")]
    assert len(r.accepted_rounds) == 1
    assert "1/2 rounds accepted" in r.summary()


# ───────────────────────────────────────────── no-suite handling

def test_absent_tests_are_not_a_test_failure(tmp_path):
    """"No test signal" and "the tests broke" reached the caller as the same thing, so
    every round of every suite-less run was rejected."""
    from solsmith.verify.forge import ForgeRunner

    runner = ForgeRunner(tmp_path)
    runner.build = lambda: (True, [])
    runner._run = lambda *a, **k: type(
        "P", (), {"stdout": "No tests found in project!", "stderr": "", "returncode": 0})()
    fb = runner.test()
    assert fb.compiled and fb.failures == [] and fb.tests_total == 0


# ───────────────────────────────────────────── progress events

def test_every_started_round_also_reports_completion():
    """The web UI keys a spinner off round_start and clears it on round_done. A vacuous
    round `continue`s past the emit, so its spinner span forever -- the run looked hung
    on exactly the contracts where nothing could be patched."""
    import inspect

    from solsmith import optimise as mod

    src = inspect.getsource(mod.optimise)
    starts = src.count('emit(stage="round_start"')
    dones = src.count('emit(stage="round_done"')
    assert starts == 1
    assert dones >= 2, "the vacuous-round branch must emit a completion too"


def test_the_event_stages_the_ui_consumes_are_all_emitted():
    import inspect

    from solsmith import optimise as mod

    src = inspect.getsource(mod.optimise)
    for stage in ("scaffold", "baseline", "analysed", "round_start",
                  "round_done", "retrieved", "done"):
        assert f'stage="{stage}"' in src, stage


def test_events_are_optional():
    """Every CLI path calls optimise() without a callback."""
    import inspect

    from solsmith import optimise as mod

    assert inspect.signature(mod.optimise).parameters["on_event"].default is None


# ───────────────────────────────────────────── adversarial reach

def test_a_withdrawal_is_identified_by_behaviour_not_by_name():
    """Names vary (`withdraw`, `Collect`, `CashOut`) and mutability does not separate a
    withdrawal from a setter: on SmartBugs' PERSONAL_BANK the old "first non-view,
    non-payable" rule picked the setter `SetMinSum` and excluded the real drain
    `Collect` for being payable."""
    from solsmith.verify.harness_gen import Entrypoint, discover_actors

    eps = [Entrypoint(name="SetMinSum", sig="SetMinSum(uint256)",
                      params=[("uint256", "a0")]),
           Entrypoint(name="Deposit", sig="Deposit()", is_payable=True),
           Entrypoint(name="Collect", sig="Collect(uint256)",
                      params=[("uint256", "a0")], is_payable=True, sends_value=True)]
    fund, drain = discover_actors(eps)
    assert fund.sig == "Deposit()"
    assert drain.sig == "Collect(uint256)"


def test_the_funder_is_not_reused_as_the_drain_when_another_sender_exists():
    from solsmith.verify.harness_gen import Entrypoint, discover_actors

    eps = [Entrypoint(name="Deposit", sig="Deposit()", is_payable=True, sends_value=True),
           Entrypoint(name="Collect", sig="Collect()", sends_value=True)]
    fund, drain = discover_actors(eps)
    assert fund.sig == "Deposit()" and drain.sig == "Collect()"


def test_hardcoded_dependency_addresses_are_collected():
    """Real contracts point at other deployed contracts by literal address; on a fresh
    chain those are empty and Foundry reverts the call, so funding fails before an
    exploit can start."""
    from solsmith.verify.harness_gen import external_addresses

    src = ("contract C { LogFile Log = LogFile(0x0486cF65A2F2F3A392CBEa398AFB7F5f0B72FF46);"
           " address z = 0x0000000000000000000000000000000000000000; }")
    assert external_addresses(src) == ["0x0486cF65A2F2F3A392CBEa398AFB7F5f0B72FF46"]


def test_the_zero_address_is_not_treated_as_a_dependency():
    from solsmith.verify.harness_gen import external_addresses

    assert external_addresses("address a = 0x0000000000000000000000000000000000000000;") == []


def test_each_dependency_is_etched_once():
    from solsmith.verify.harness_gen import render_etch_calls

    src = "a = X(0x0486cF65A2F2F3A392CBEa398AFB7F5f0B72FF46); b = X(0x0486cF65A2F2F3A392CBEa398AFB7F5f0B72FF46);"
    out = render_etch_calls(src)
    # The invariant is about the *literal*, which appears twice in the source. address(0)
    # is etched unconditionally besides, for the unset-state-variable case.
    assert out.count("0486cF65A2F2F3A392CBEa398AFB7F5f0B72FF46") == 1
    assert out.count("vm.etch(address(0)") == 1


def test_the_stub_returns_a_word_so_typed_calls_decode():
    """An empty return satisfies a void call and breaks one returning a value."""
    from solsmith.verify.harness_gen import render_etch_calls

    out = render_etch_calls("x = X(0x0486cF65A2F2F3A392CBEa398AFB7F5f0B72FF46);")
    assert 'hex"60206000f3"' in out            # PUSH1 0x20, PUSH1 0x00, RETURN


# ─────────────────────────────────────────── a broken verifier is not a clean result

def _round(reason: str, tier: str | None = None, accepted: bool = False):
    from solsmith.optimise import RoundOutcome
    return RoundOutcome(function="f()", patterns=["p"], mode="STRICT",
                        accepted=accepted, reason=reason, tier=tier)


def _report(rounds):
    from solsmith.optimise import OptimiseReport
    return OptimiseReport(contract="C", original_source="x", final_source="x",
                          rounds=rounds)


def test_every_verification_inconclusive_is_reported_as_broken():
    """A harness that will not compile rejects every round with tier=NONE.

    That printed "no verified improvement found" and exited 0, which is
    indistinguishable from the legitimate case -- so the end-to-end suite scored it a
    pass while the whole CONDITIONAL path was dead.
    """
    r = _report([_round("equivalence not established: mode=STRICT tier=NONE"),
                 _round("equivalence not established: mode=STRICT tier=NONE")])
    assert r.verification_broken


def test_one_conclusive_tier_means_verification_works():
    r = _report([_round("equivalence not established: mode=STRICT tier=NONE"),
                 _round("equivalence not established: mode=STRICT tier=T2_FUZZ",
                        tier="T2_FUZZ")])
    assert not r.verification_broken


def test_rounds_rejected_before_verification_are_not_evidence():
    """A patcher no-op never reaches the verifier, so it says nothing about its health.

    Counting those would report a broken verifier for any contract where no rule
    matched -- the most common outcome of the deterministic patcher.
    """
    r = _report([_round("patcher returned the source unchanged"),
                 _round("patched contract does not compile: ['x']")])
    assert not r.verification_broken


def test_an_accepted_round_is_not_a_broken_verifier():
    r = _report([_round("verified", tier="T3_SYMBOLIC", accepted=True)])
    assert not r.verification_broken
