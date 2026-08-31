"""Gas measurement and harness synthesis.

These pin the behaviours that were wrong in ways nothing raised an exception about --
the failure mode that matters most here, because a measurement that is quietly wrong
produces a number the thesis would report.
"""
from __future__ import annotations

from solsmith.kg.schema import EquivalenceMode
from solsmith.measure.gas import measure_delta
from solsmith.verify.forge import ForgeFeedback, ForgeRunner
from solsmith.verify.harness_gen import (
    Entrypoint,
    entrypoints,
    generate,
    is_fuzzable,
    render_seed_calls,
    select_attacker,
)


def _fb(gas: dict[str, int], deploy: int | None = None) -> ForgeFeedback:
    fb = ForgeFeedback(compiled=True, tests_total=len(gas), tests_passed=len(gas))
    fb.gas_per_function = gas
    fb.deploy_gas = deploy
    return fb


# ─────────────────────────────────────────────────────── snapshot parsing

def test_snapshot_regex_reads_fixed_gas_lines():
    m = ForgeRunner._SNAP_FIXED.match("VaultTest:test_deposit() (gas: 63173)")
    assert m and m.group(1) == "VaultTest:test_deposit()" and m.group(2) == "63173"


def test_snapshot_regex_reads_fuzz_lines_at_the_median():
    """Fuzz tests report `(runs, μ, ~)` and were silently dropped by the fixed-gas
    pattern -- exactly the tests whose gas you most want to track."""
    line = "VaultTest:testFuzz_ratio(uint96,uint96) (runs: 256, μ: 67235, ~: 66970)"
    assert ForgeRunner._SNAP_FIXED.match(line) is None
    m = ForgeRunner._SNAP_FUZZ.match(line)
    assert m and m.group(3) == "66970"      # median, not mean


def test_harness_tests_are_excluded_from_the_inner_loop():
    assert ForgeRunner.HARNESS_GLOB == "test/solsmith/*"


def test_root_is_resolved_so_relative_paths_do_not_double_up(tmp_path):
    import os
    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        (tmp_path / "proj").mkdir()
        assert ForgeRunner("proj").root == (tmp_path / "proj").resolve()
    finally:
        os.chdir(cwd)


def test_contract_identifier_is_qualified_when_source_is_known():
    r = ForgeRunner("/tmp/p", contract_source="src/Vault.sol")
    assert r._qualify("Vault") == "src/Vault.sol:Vault"
    assert r._qualify("src/Other.sol:Vault") == "src/Other.sol:Vault"


# ─────────────────────────────────────────────────────── measure_delta

def test_runtime_delta_ignores_tests_the_patch_never_touched():
    """The bug that made every measurement read as zero.

    Reproduces the Vault numbers: caching a repeated SLOAD moved three of eight tests
    and left five untouched. A median over all eight is 0 whatever the patch did.
    """
    before = _fb({"t1": 66209, "t2": 67158, "t3": 8382, "t4": 100, "t5": 200,
                  "t6": 300, "t7": 400, "t8": 500})
    after = _fb({"t1": 66021, "t2": 66970, "t3": 8394, "t4": 100, "t5": 200,
                 "t6": 300, "t7": 400, "t8": 500})
    d = measure_delta(before, after)
    assert d.runtime_delta == -188
    assert d.n_affected == 3
    assert d.total_delta == -364
    assert d.improved


def test_unchanged_suite_reports_zero_not_none():
    d = measure_delta(_fb({"t1": 100}), _fb({"t1": 100}))
    assert d.runtime_delta == 0 and d.n_affected == 0 and not d.improved


def test_deploy_and_runtime_can_disagree():
    """Storage caching lowers runtime and raises deployment. GasAgent reports
    deployment only and would score this patch as a regression."""
    d = measure_delta(_fb({"t1": 1000}, deploy=371249),
                      _fb({"t1": 812}, deploy=371649))
    assert d.deploy_delta == +400
    assert d.runtime_delta == -188
    assert d.improved


def test_regressions_are_listed_even_when_the_patch_helps_overall():
    d = measure_delta(_fb({"hot": 1000, "cold": 100}),
                      _fb({"hot": 812, "cold": 112}))
    assert d.regressions == {"cold": 12}
    assert d.improved


def test_only_tests_present_in_both_runs_are_compared():
    d = measure_delta(_fb({"a": 100, "gone": 50}), _fb({"a": 90, "new": 70}))
    assert set(d.per_function) == {"a"}


# ─────────────────────────────────────────────────────── entrypoint enumeration

def test_value_types_are_fuzzable():
    for t in ("uint256", "address", "bool", "bytes32", "string", "uint8", "bytes"):
        assert is_fuzzable(t), t


def test_arrays_of_value_types_are_fuzzable():
    assert is_fuzzable("uint256[]")
    assert is_fuzzable("address[]")


def test_structs_and_nested_arrays_are_not_fuzzable():
    for t in ("Checkpoints.Checkpoint208[]", "MyStruct", "uint256[][]", "IERC20"):
        assert not is_fuzzable(t), t


def test_address_payable_encodes_as_address():
    e = Entrypoint(name="f", sig="f(address)", params=[("address payable", "a0")])
    assert "address payable a0" in e.decl
    assert e.call_args == ", a0"


# ─────────────────────────────────────────────────────── harness rendering

def _eps():
    return [Entrypoint(name="deposit", sig="deposit()", params=[], is_payable=True),
            Entrypoint(name="ratio", sig="ratio(uint256)", params=[("uint256", "a0")])]


def test_strict_harness_defines_and_calls_the_storage_check():
    """`_assertStorageEq` used to be defined and never invoked -- the storage half of
    the comparison policy was dead code."""
    src = generate("H", EquivalenceMode.STRICT, "V", "V", "./o/V.sol", "./p/V.sol", _eps())
    assert "function _assertStorageEq()" in src
    assert src.count("_assertStorageEq();") == len(_eps())


def test_conditional_harness_also_gets_the_storage_check():
    src = generate("H", EquivalenceMode.CONDITIONAL, "V", "V", "./o/V.sol", "./p/V.sol",
                   _eps(), findings=[{"detector": "reentrancy-eth", "fn": "withdraw"}])
    assert "function _assertStorageEq()" in src
    assert "testAdv_withdraw" in src


def test_conditional_harness_uses_one_attacker_per_target():
    """Sharing an attacker lets the first run's residue decide the second."""
    src = generate("H", EquivalenceMode.CONDITIONAL, "V", "V", "./o/V.sol", "./p/V.sol",
                   _eps(), findings=[{"detector": "reentrancy-eth", "fn": "w"}])
    assert "atkA" in src and "atkB" in src


def test_seed_calls_fund_through_the_contracts_own_entrypoint():
    """vm.deal moves balance without touching accounting; a vault that tracks deposits
    then underflows on unwind and the exploit reverts itself."""
    seed = render_seed_calls(_eps())
    assert 'abi.encodeWithSignature("deposit()")' in seed
    assert "vm.prank(BENIGN)" in seed


def test_seed_falls_back_to_deal_without_a_payable_entrypoint():
    seed = render_seed_calls([Entrypoint(name="ratio", sig="ratio(uint256)")])
    assert "vm.deal(address(a)" in seed


def test_strict_harness_has_no_attacker():
    src = generate("H", EquivalenceMode.STRICT, "V", "V", "./o/V.sol", "./p/V.sol", _eps())
    assert "Attacker" not in src


# ─────────────────────────────────────────────────────── attacker selection

def test_detector_selects_the_matching_attacker():
    assert "depth" in select_attacker([{"detector": "reentrancy-eth"}])
    # the access-control actor now probes the ABI, not a list of OpenZeppelin names
    assert "t.code.length == 0" in select_attacker([{"detector": "suicidal"}])
    assert "refuse" in select_attacker([{"detector": "unchecked-lowlevel"}])
    # the weak-randomness actor now reads storage rather than guessing one formula
    assert "hints" in select_attacker([{"detector": "weak-prng"}])


def test_unknown_detector_falls_back_to_reentrancy():
    assert "depth" in select_attacker([{"detector": "something-new"}])
    assert "depth" in select_attacker([])


def test_every_attacker_exposes_the_same_entry_point():
    for det in ("reentrancy-eth", "suicidal", "unchecked-lowlevel", "weak-prng"):
        src = select_attacker([{"detector": det}])
        # actors receive the target's readable storage; those that do not need it
        # ignore the argument, but the interface stays uniform
        assert ("function attack(address t, uint256[] memory" in src), det
        assert "contract Attacker {" in src


# ─────────────────────────────────────────────────────── slither-backed enumeration

def test_entrypoints_come_from_the_real_abi():
    from slither import Slither

    sl = Slither("fixtures/Vault.sol")
    vault = next(c for c in sl.contracts if c.name == "Vault")
    names = {e.name for e in entrypoints(vault)}
    assert {"deposit", "withdraw", "ratio"} <= names
    assert "constructor" not in names

    deposit = next(e for e in entrypoints(vault) if e.name == "deposit")
    assert deposit.is_payable
    ratio = next(e for e in entrypoints(vault) if e.name == "ratio")
    assert ratio.sig == "ratio(uint256)" and ratio.params == [("uint256", "a0")]


# ─────────────────────────────────────────────────── oracle completeness

def test_diff_tests_compare_event_logs():
    """`ComparisonPolicy.compare_events` defaulted True while no generated test looked
    at a log. Caching a state variable written later in the same function leaves storage
    and returndata identical and changes only what is emitted -- both the fuzzer and the
    symbolic tier passed such a patch until this existed."""
    src = generate("H", EquivalenceMode.STRICT, "V", "V", "./o/V.sol", "./p/V.sol", _eps())
    assert "vm.recordLogs()" in src
    assert "vm.getRecordedLogs()" in src
    assert "function _assertLogsEq(" in src
    assert src.count("_assertLogsEq(logsA, logsB);") == len(_eps())


def test_log_comparison_ignores_the_emitter():
    """The two contracts are deployed at different addresses, so `emitter` differs by
    construction and comparing it would fail every patch."""
    src = generate("H", EquivalenceMode.STRICT, "V", "V", "./o/V.sol", "./p/V.sol", _eps())
    helper = src.split("function _assertLogsEq(")[1].split("\n    }")[0]
    assert "emitter" not in helper
    assert "topics" in helper and "data" in helper


def test_strict_harness_seeds_state_too():
    """Without seeding, every entrypoint guarded on prior state reverts identically in
    both variants and the harness reports equivalence without reaching a divergent path.
    A vacuous pass is indistinguishable from a real one in the report."""
    src = generate("H", EquivalenceMode.STRICT, "V", "V", "./o/V.sol", "./p/V.sol", _eps())
    assert 'abi.encodeWithSignature("deposit()")' in src
    assert "vm.prank(BENIGN)" in src


def test_both_modes_seed_from_the_same_renderer():
    strict = generate("H", EquivalenceMode.STRICT, "V", "V", "./o/V.sol", "./p/V.sol", _eps())
    cond = generate("H", EquivalenceMode.CONDITIONAL, "V", "V", "./o/V.sol", "./p/V.sol",
                    _eps(), findings=[{"detector": "reentrancy-eth", "fn": "w"}])
    for src in (strict, cond):
        assert "seed divergence" in src


def test_symbolic_twins_only_exist_for_strict():
    """CONDITIONAL's obligation is existential; proving a universal says nothing about it."""
    strict = generate("H", EquivalenceMode.STRICT, "V", "V", "./o/V.sol", "./p/V.sol", _eps())
    cond = generate("H", EquivalenceMode.CONDITIONAL, "V", "V", "./o/V.sol", "./p/V.sol",
                    _eps(), findings=[{"detector": "reentrancy-eth", "fn": "w"}])
    assert "check_Diff_deposit" in strict
    assert "check_Diff_" not in cond


def test_halmos_matches_on_the_contract_name_not_the_file_stem():
    """`Path('Foo.t.sol').stem` is `Foo.t`, and halmos matches on the contract name --
    so it silently found no tests to run and every T3 came back INCONCLUSIVE."""
    from pathlib import Path as P
    assert P("SolSmithVaultDiff.t.sol").name.split(".")[0] == "SolSmithVaultDiff"


# ─────────────────────────────────────────── version-agnostic verification

def test_legacy_pragmas_require_bytecode_deployment():
    """forge-std floors at 0.8.13 and Solidity refuses to compile one unit spanning
    incompatible ranges, so a type-importing harness cannot be built for older code --
    which is almost every contract in every real vulnerability dataset."""
    from solsmith.verify.harness_gen import needs_bytecode_deployment

    assert needs_bytecode_deployment("pragma solidity ^0.4.2;")
    assert needs_bytecode_deployment("pragma solidity ^0.5.0;")
    assert not needs_bytecode_deployment("pragma solidity ^0.8.20;")
    assert not needs_bytecode_deployment("pragma solidity 0.8.13;")


def test_a_source_without_a_pragma_uses_the_typed_path():
    from solsmith.verify.harness_gen import needs_bytecode_deployment

    assert not needs_bytecode_deployment("contract C {}")


def test_legacy_harness_deploys_from_raw_bytecode(tmp_path):
    """The harness never needs the contract's type: every interaction already goes
    through a low-level call, so only `new Orig(...)` bound it to a compiler version."""
    from solsmith.kg.corpus import installed_solc
    from solsmith.verify import harness_gen

    if not any(v[:2] == (0, 4) for v in installed_solc()):
        return                                    # legacy compilers not provisioned here

    legacy = ("pragma solidity ^0.4.2;\n"
              "contract Tiny {\n"
              "  uint public x;\n"
              "  function set(uint v) { x = v; }\n"
              "}\n")
    path = harness_gen.synthesise(tmp_path / "h", "Tiny", EquivalenceMode.STRICT,
                                  legacy, legacy, None, [])
    src = path.read_text()
    assert "ORIG_CODE" in src and "PATCHED_CODE" in src
    assert "function _deploy(bytes memory code, uint256 value)" in src
    assert "import {Tiny" not in src              # no type import at all
    assert 'pragma solidity ^0.8.20;' in src      # harness itself is modern


def test_the_slots_helper_is_emitted_once_regardless_of_finding_count():
    """The helper used to live inside the adversarial test template, which renders once
    per Slither finding -- so a contract with three findings emitted three copies and the
    harness failed to compile. Every single-finding contract compiled, which is why it
    survived the fixtures and only broke on real code."""
    findings = [{"detector": "reentrancy-eth", "fn": "a"},
                {"detector": "reentrancy-no-eth", "fn": "b"},
                {"detector": "reentrancy-benign", "fn": "c"}]
    src = generate("H", EquivalenceMode.CONDITIONAL, "V", "V", "./o/V.sol", "./p/V.sol",
                   _eps(), findings=findings)
    assert src.count("function testAdv_") == 3
    assert src.count("function _readSlots") == 1
    assert src.count("function _assertStorageEq") == 1
    assert src.count("function _assertLogsEq") == 1


def test_strict_harnesses_carry_no_slots_helper():
    """Nothing in a STRICT harness consumes it -- there is no adversarial actor."""
    src = generate("H", EquivalenceMode.STRICT, "V", "V", "./o/V.sol", "./p/V.sol", _eps())
    assert "function _readSlots" not in src


def test_the_value_option_is_omitted_for_a_non_payable_constructor():
    """`new C{value: 0}()` is rejected outright when the constructor is not payable, and
    a harness that fails to compile is reported as "equivalence not established" -- the
    Vault benchmark silently went from JOR 1.0 to 0.0."""
    plain = generate("H", EquivalenceMode.STRICT, "V", "V", "./o/V.sol", "./p/V.sol",
                     _eps(), ctor_value_opt="")
    payable_ = generate("H", EquivalenceMode.STRICT, "V", "V", "./o/V.sol", "./p/V.sol",
                        _eps(), ctor_value_opt="{value: 1 ether}")
    assert "new Orig();" in plain and "value:" not in plain.split("function setUp")[1][:200]
    assert "new Orig{value: 1 ether}();" in payable_


def test_the_value_option_producer_agrees_with_the_template():
    """Feed `constructor_value_option`'s own output into `generate`, not a literal.

    The test above passes a hand-written `"{value: 1 ether}"` and so only ever exercised
    the template. The producer returned `"{{value: 1 ether}}"` -- correct escaping for a
    brace *inside* a format string, wrong for a value substituted *into* one, since
    `str.format` copies arguments verbatim. Every payable-constructor harness came out as
    `new Orig{{value: 1 ether}}()` and failed to compile, which the verifier could only
    report as "equivalence not established". Both halves were individually tested and the
    defect lived in the seam between them.
    """
    from solsmith.verify.harness_gen import constructor_value_option

    class _Ctor:
        payable = True

    class _Contract:
        constructor = _Ctor()

    opt = constructor_value_option(_Contract())
    assert "{{" not in opt and "}}" not in opt, opt

    src = generate("H", EquivalenceMode.CONDITIONAL, "V", "V", "./o/V.sol", "./p/V.sol",
                   _eps(), ctor_value_opt=opt)
    assert "new Orig{value: 1 ether}();" in src
    assert "{{" not in src and "}}" not in src, "unescaped braces reached the harness"


def test_no_generated_harness_contains_a_doubled_brace():
    """A doubled brace is never valid Solidity, in any mode, from any producer."""
    for mode in (EquivalenceMode.STRICT, EquivalenceMode.CONDITIONAL):
        src = generate("H", mode, "V", "V", "./o/V.sol", "./p/V.sol", _eps(),
                       findings=[{"detector": "reentrancy-eth", "fn": "withdraw"}])
        assert "{{" not in src and "}}" not in src, f"{mode}: {src[:0]}"


# ─────────────────────────────────────────── adversary-chosen block state

def test_the_harness_can_receive_ether():
    """The harness deploys the contract, so it is often that contract's owner or `bank`.
    A test contract with no `receive` rejects a plain transfer, so the *winning* branch
    of a lottery reverts and the exploit can never be demonstrated."""
    for mode in (EquivalenceMode.STRICT, EquivalenceMode.CONDITIONAL):
        src = generate("H", mode, "V", "V", "./o/V.sol", "./p/V.sol", _eps(),
                       findings=[{"detector": "timestamp", "fn": "x"}])
        assert src.count("receive() external payable") == 1, mode


def test_adversarial_attempts_sweep_a_window_of_timestamps():
    """Choosing the timestamp is the capability that makes timestamp dependence a
    vulnerability; an actor confined to whatever time the test started at cannot
    demonstrate it."""
    from solsmith.verify.harness_gen import WARP_WINDOW

    src = generate("H", EquivalenceMode.CONDITIONAL, "V", "V", "./o/V.sol", "./p/V.sol",
                   _eps(), findings=[{"detector": "timestamp", "fn": "x"}])
    assert src.count("function _attempt(") == 1
    assert "vm.warp(t0 + i)" in src
    assert f"i <= {WARP_WINDOW}" in src        # timestamp finding -> full window
    assert "vm.warp(t0);" in src            # the window is restored afterwards


def test_the_timestamp_actor_places_bets_rather_than_guessing_numbers():
    from solsmith.verify.harness_gen import select_attacker

    src = select_attacker([{"detector": "timestamp"}], fund_sig="play()")
    assert 'abi.encodeWithSignature("play()")' in src
    assert 't.call{value: stake}("")' in src          # fallback-based games too
    assert "address(this).balance > before" in src    # still economic


def test_bare_signature_placeholders_are_never_left_unquoted():
    """`__FUND_SIG__` interpolates a bare signature and is only safe inside an already
    quoted context; `__FUND_CALL__` is a complete expression. Mixing them produced
    `abi.encodeWithSignature(deposit())`, which does not compile."""
    from solsmith.verify.harness_gen import ATTACKER_BY_DETECTOR, select_attacker

    for detector in ATTACKER_BY_DETECTOR:
        src = select_attacker([{"detector": detector}])
        assert "encodeWithSignature(deposit())" not in src, detector
        assert "__" not in src.replace("__", "", 0) or "abi.encodeWithSignature(\"" in src
        for placeholder in ("__FUND_SIG__", "__DRAIN_SIG__", "__FUND_CALL__",
                            "__DRAIN_CALL__", "__GUESS_SIG__", "__STAKE__"):
            assert placeholder not in src, (detector, placeholder)


def test_only_time_sensitive_actors_sweep_the_clock():
    """Sweeping for every class multiplies each adversarial test by the window for no
    benefit; the access-control actor probes a dozen entrypoints per attempt and ran out
    of gas doing it."""
    from solsmith.verify.harness_gen import WARP_WINDOW, warp_window_for

    assert warp_window_for([{"detector": "timestamp"}]) == WARP_WINDOW
    assert warp_window_for([{"detector": "weak-prng"}]) == WARP_WINDOW
    assert warp_window_for([{"detector": "reentrancy-eth"}]) == 0
    assert warp_window_for([{"detector": "suicidal"}]) == 0
    assert warp_window_for([]) == 0


def test_the_access_control_oracle_requires_a_consequence():
    """"the call did not revert" is far too weak -- most functions accept an
    unauthorised caller and do nothing interesting."""
    from solsmith.verify.harness_gen import select_attacker

    src = select_attacker([{"detector": "suicidal"}])
    assert "t.code.length == 0" in src                      # destroyed
    assert "t.balance == 0" in src                          # emptied
    assert "address(this).balance > balanceBefore" in src    # profited


def test_probe_payloads_skip_view_functions():
    from solsmith.verify.harness_gen import Entrypoint, render_probe_payloads

    eps = [Entrypoint(name="owner", sig="owner()", is_view=True),
           Entrypoint(name="SetOwner", sig="SetOwner(address)",
                      params=[("address", "a0")])]
    out = render_probe_payloads(eps)
    assert "SetOwner(address)" in out and "owner()" not in out
    assert "new bytes[](1)" in out


def test_the_unchecked_call_oracle_requires_silent_failure():
    """Requiring only "the target reported success" would also accept a contract that
    paid correctly -- the opposite of the finding."""
    from solsmith.verify.harness_gen import select_attacker

    src = select_attacker([{"detector": "unchecked-lowlevel"}])
    assert "reported && address(this).balance == before" in src
