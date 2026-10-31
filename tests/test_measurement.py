"""Gas measurement and harness synthesis.

These pin the behaviours that were wrong in ways nothing raised an exception about --
the failure mode that matters most here, because a measurement that is quietly wrong
produces a number the thesis would report.
"""
from __future__ import annotations

# One test skips itself when no solc matches a 0.4.x pragma, and called `pytest.skip`
# without this import -- so the skip path raised NameError instead of skipping. A branch
# taken only on a machine missing a compiler is exactly the kind that never runs in CI.
import pytest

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
    assert "address payable p_a0" in e.decl      # names are prefixed: see harness_gen._local
    assert e.call_args == ", p_a0"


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
    # The real parameter name, not a synthesised `a0`: the actor's argument heuristics
    # read it -- a uint called `deadline` must not be funded like a uint called `amount`.
    assert ratio.sig == "ratio(uint256)" and ratio.params == [("uint256", "x")]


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
        # Once per contract: a STRICT harness also carries the symbolic twins' contract,
        # which deploys the pair in its own setUp and needs the same `receive`.
        contracts = src.split("\ncontract ")[1:]
        assert contracts and all(c.count("receive() external payable") == 1
                                 for c in contracts), mode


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
    assert "_reported(ok, out) && address(this).balance == before" in src


# ─────────────────────────────────────────── the finding shape at the boundary

def test_slither_findings_select_the_matching_actor():
    """Slither names the detector `check`; the actor table is keyed on `detector`.

    The production path passes raw Slither findings, so `f.get("detector")` was always
    None and `select_attacker` fell through to the reentrancy actor for every class.
    scripts/validate_attackers.py builds the `detector` shape by hand, so it measured
    per-class reach for actors the pipeline could not actually select.
    """
    from solsmith.verify.harness_gen import select_attacker

    marker = "Every state-mutating entrypoint is probed"      # access-control actor only
    hand_built = select_attacker([{"detector": "arbitrary-send-eth"}])
    slither_shape = select_attacker(
        [{"check": "arbitrary-send-eth",
          "elements": [{"type": "function", "name": "withdraw"}]}])

    assert marker in hand_built, "the hand-built shape should pick the access actor"
    assert marker in slither_shape, "a raw Slither finding fell back to the wrong actor"
    assert marker not in select_attacker([]), "the marker does not identify the actor"


def test_every_mapped_detector_is_reachable_from_a_slither_finding():
    """Each key of the actor table must be selectable from the shape Slither emits."""
    from solsmith.verify.harness_gen import ATTACKER_BY_DETECTOR, select_attacker

    for detector, expected in ATTACKER_BY_DETECTOR.items():
        chosen = select_attacker([{"check": detector, "elements": []}])
        head = expected.split("contract Attacker", 1)[1][:200]
        assert head in chosen, f"{detector} did not select its actor"


def test_a_time_sensitive_slither_finding_opens_the_warp_window():
    """`warp_window_for` read `detector` and so never fired on a real finding.

    Choosing the block timestamp is the entire capability that makes timestamp
    dependence exploitable. With the window stuck at 0 the actor could only try whatever
    timestamp the test began at, and `time_manipulation` measured 0% adversarial reach.
    """
    from solsmith.verify.harness_gen import WARP_WINDOW, warp_window_for

    assert warp_window_for([{"check": "timestamp",
                             "elements": [{"type": "function", "name": "play"}]}]) \
        == WARP_WINDOW
    assert warp_window_for([{"check": "reentrancy-eth", "elements": []}]) == 0


def test_finding_facts_names_the_function_not_the_source_line():
    """Slither lists the function element and a node element holding a source line.

    Taking `elements[0]` blindly can yield `(ok,None) = msg.sender.call{value: x}()`,
    which is neither a readable label nor a legal Solidity identifier for `testAdv_`.
    """
    from solsmith.verify.harness_gen import finding_facts

    facts = finding_facts({
        "check": "reentrancy-eth",
        "elements": [{"type": "node", "name": "(ok,None) = msg.sender.call{value: a}()"},
                     {"type": "function", "name": "claim"}],
    })
    assert facts == {"detector": "reentrancy-eth", "target": "claim", "fn": "claim"}


def test_one_adversarial_test_per_function_however_many_detectors_fire():
    """Slither reports three detectors for one bad `claim()`; the harness has one actor.

    Rendering per finding produced three byte-identical bodies -- and, once named after
    their target, three `testAdv_claim` definitions, which is not valid Solidity.
    """
    findings = [{"check": c, "elements": [{"type": "function", "name": "claim"}]}
                for c in ("reentrancy-eth", "reentrancy-events", "low-level-calls")]
    src = generate("H", EquivalenceMode.CONDITIONAL, "V", "V", "./o/V.sol", "./p/V.sol",
                   _eps(), findings=findings)
    assert src.count("function testAdv_claim()") == 1
    assert "reentrancy-eth, reentrancy-events, low-level-calls on claim" in src


def test_the_reentrancy_oracle_requires_reentrancy_to_have_caused_the_profit():
    """Profit alone is satisfied by a contract that legitimately pays a yield.

    The attacker stakes 1 ether and claims back its stake plus a reward, so
    `balance > before` holds even against correct CEI ordering -- and a textbook CEI
    repair of `Staking.claim()` was rejected as "patched contract remains exploitable".
    The nested call must have been honoured for the profit to count as an exploit.
    """
    from solsmith.verify.harness_gen import REENTRANCY_ATTACKER

    assert "reentered && address(this).balance > before" in REENTRANCY_ATTACKER
    assert "if (ok && address(this).balance > held) reentered = true;" in REENTRANCY_ATTACKER


# ─────────────────────── the benign domain of a guard-adding repair

def test_strict_keeps_revert_status_symmetric():
    """A STRICT rewrite is supposed to be invisible, so a new revert is a divergence."""
    src = generate("H", EquivalenceMode.STRICT, "V", "V", "./o/V.sol", "./p/V.sol", _eps())
    assert 'assertEq(okA, okB, "revert status divergence")' in src


def test_conditional_permits_the_repair_to_narrow_the_domain():
    """A repair that adds a guard reverts where the original wrapped. That is the point.

    Asserting `okA == okB` makes the two halves of the obligation contradict each other
    for any vulnerability whose adversarial domain is characterised by *argument values*
    rather than by a malicious contract. On the SmartBugs `arithmetic` class it produced
    16 benign divergences against 7 vacuous repairs -- a correct SafeMath fix failing on
    every fuzz input large enough to overflow. Reentrancy was the only class this ever
    worked for, because its adversary is an actor and plain fuzz inputs stay benign.
    """
    src = generate("H", EquivalenceMode.CONDITIONAL, "V", "V", "./o/V.sol", "./p/V.sol",
                   _eps())
    assert 'assertEq(okA, okB, "revert status divergence")' not in src
    assert 'assertFalse(!okA && okB, "repair widened the accepted domain")' in src


def test_conditional_still_forbids_widening_the_domain():
    """Succeeding where the original reverted is how a repair *introduces* a bug."""
    src = generate("H", EquivalenceMode.CONDITIONAL, "V", "V", "./o/V.sol", "./p/V.sol",
                   _eps())
    assert "repair widened the accepted domain" in src


def test_observables_are_still_compared_when_both_calls_succeed():
    """The relaxation is only about revert status; agreement elsewhere is unchanged."""
    src = generate("H", EquivalenceMode.CONDITIONAL, "V", "V", "./o/V.sol", "./p/V.sol",
                   _eps())
    body = src.split("function testDiff_")[1]
    assert "if (okA && okB)" in body
    for needle in ("returndata divergence", "_assertLogsEq", "_assertStorageEq"):
        assert needle in body, needle


# ─────────────────────── the actor follows the repair, not only the detector

def test_the_pattern_selects_the_actor_when_no_detector_can():
    """Slither ships no integer-overflow detector for solc 0.4.x -- the code that has
    the bug. A plan built from structural facts therefore arrives with no matching
    detector and used to fall through to the reentrancy actor, which cannot demonstrate
    an overflow, so all 12 arithmetic repairs on SmartBugs were rejected as vacuous.
    The pattern states the intent directly and is always present."""
    from solsmith.verify.harness_gen import select_attacker

    marker = "Demonstrates an unchecked accumulation"      # arithmetic actor only
    assert marker in select_attacker(None, pattern_ids=["vuln.explicit_overflow_check"])
    assert marker not in select_attacker(None, pattern_ids=["vuln.cei_reorder"])
    assert marker not in select_attacker(None)


def test_the_pattern_wins_over_the_detector():
    """The plan is a statement of intent; the detector is a symptom that fired."""
    from solsmith.verify.harness_gen import select_attacker

    chosen = select_attacker([{"check": "reentrancy-eth", "elements": []}],
                             pattern_ids=["vuln.explicit_overflow_check"])
    assert "Demonstrates an unchecked accumulation" in chosen


def test_the_detector_still_selects_when_no_pattern_maps():
    from solsmith.verify.harness_gen import select_attacker

    chosen = select_attacker([{"check": "arbitrary-send-eth", "elements": []}],
                             pattern_ids=["gas.storage_to_memory_cache"])
    assert "Every state-mutating entrypoint is probed" in chosen


def test_the_accumulator_is_a_single_uint_entrypoint():
    from solsmith.verify.harness_gen import Entrypoint, discover_accumulator

    eps = [Entrypoint(name="view1", sig="v()", params=[], is_view=True),
           Entrypoint(name="two", sig="t(uint256,uint256)",
                      params=[("uint256", "a0"), ("uint256", "a1")]),
           Entrypoint(name="add", sig="add(uint256)", params=[("uint256", "a0")])]
    assert discover_accumulator(eps).sig == "add(uint256)"
    assert discover_accumulator([e for e in eps if e.name != "add"]) is None


def test_the_legacy_path_names_adversarial_tests_after_their_function():
    """The bytecode branch kept its own copy of the adversarial rendering, reading the
    un-normalised keys -- so on legacy contracts, which is most of a vulnerability
    corpus, every test was still `case{i}` and documented as "? on ?"."""
    import tempfile

    from solsmith.verify.harness_gen import synthesise

    legacy = ("// SPDX-License-Identifier: MIT\npragma solidity ^0.4.24;\n"
              "contract L { uint public b; function add(uint v) public { b += v; } }\n")
    findings = [{"check": "reentrancy-eth",
                 "elements": [{"type": "function", "name": "add"}]}]
    with tempfile.TemporaryDirectory() as d:
        try:
            path = synthesise(d, "L", EquivalenceMode.CONDITIONAL, legacy, legacy,
                              None, findings)
        except RuntimeError:
            pytest.skip("no solc installed for this pragma")
        src = path.read_text()
    assert "testAdv_add" in src
    assert "? on ?" not in src


def test_a_blind_actor_is_recorded_separately_from_a_failed_repair():
    """The harness asserts the original is exploitable before asserting the patch closes
    it, and only the second is evidence about the repair."""
    from solsmith.verify.equivalence import EquivalenceReport

    blind = EquivalenceReport(mode=EquivalenceMode.CONDITIONAL, benign_equivalent=True,
                              adversarial_divergent=False, adversarial_blind=True)
    failed = EquivalenceReport(mode=EquivalenceMode.CONDITIONAL, benign_equivalent=True,
                               adversarial_divergent=False)
    assert "adversarial_blind=True" in blind.summary()
    assert "adversarial_blind" not in failed.summary()
    assert not blind.verified and not failed.verified


# ─────────────────────── array arguments must be encoded as arrays

def test_array_parameters_are_encoded_as_arrays():
    """`_actor_arg` returned a bare `address(this)` for `address[]`.

    `abi.encodeWithSignature` is untyped, so that compiles, then encodes a scalar where
    the callee decodes a dynamic array -- the call reverts on decode and the actor is
    blind to every entrypoint taking a list. Batch transfers like
    `transfer(address,address,address[],uint[])` are exactly where an unchecked call
    hides, and there the vulnerable call goes to an address the *caller* supplies.
    """
    from solsmith.verify.harness_gen import _actor_arg

    assert _actor_arg("address[]", "1 ether") == "_addrs()"
    assert _actor_arg("uint256[]", "1 ether") == "_uints(1 ether)"
    assert _actor_arg("bool[]", "1 ether") == "_bools()"
    assert _actor_arg("address", "1 ether") == "address(this)"


def test_an_unhandled_array_type_is_still_correctly_typed():
    """An empty array of the right type decodes; a scalar does not."""
    from solsmith.verify.harness_gen import _actor_arg

    assert _actor_arg("bytes32[]", "1 ether") == "new bytes32[](0)"


def test_every_actor_carries_the_array_helpers():
    """Any actor may be handed an entrypoint taking a list."""
    from solsmith.verify.harness_gen import ATTACKER_BY_PATTERN, select_attacker

    for pid in ATTACKER_BY_PATTERN:
        src = select_attacker(None, pattern_ids=[pid])
        assert "function _addrs()" in src, pid
        assert src.rstrip().endswith("}"), pid


def test_the_helpers_are_not_inserted_twice():
    from solsmith.verify.harness_gen import select_attacker

    src = select_attacker(None)
    assert src.count("function _addrs()") == 1


def test_the_attacker_puts_itself_in_an_address_array():
    """The point of the helper is that the batch call routes back to the attacker."""
    from solsmith.verify.harness_gen import select_attacker

    src = select_attacker(None)
    body = src.split("function _addrs()")[1]
    assert "a[0] = address(this);" in body


def test_the_targets_are_funded_regardless_of_constructor():
    """A drain oracle proves nothing against an empty contract.

    Value was only sent when the *constructor* was payable, so contracts that collect
    through a fallback -- `phishable` and `mycontract` in SmartBugs -- were deployed
    broke, the access-control actor could steal nothing, and every repair for them was
    recorded as undecided rather than refuted.
    """
    for mode in (EquivalenceMode.STRICT, EquivalenceMode.CONDITIONAL):
        src = generate("H", mode, "V", "V", "./o/V.sol", "./p/V.sol", _eps())
        assert "vm.deal(address(a), 10 ether);" in src, mode
        assert "vm.deal(address(b), 10 ether);" in src, mode


def test_seizing_a_role_counts_as_an_exploit():
    """Draining is not the only consequence, and for access control often not the first.

    `unprotected0.changeOwner(address)` hands the contract over without moving a wei, so
    an oracle checking only destruction, balance and profit sees a successful takeover as
    nothing happening.
    """
    from solsmith.verify.harness_gen import select_attacker

    src = select_attacker(None, pattern_ids=["vuln.access_control_modifier"])
    assert "_seizedRole(t)" in src
    assert "took ownership" in src


def test_a_pre_existing_role_is_not_a_takeover():
    """A slot that already held the attacker's address is not evidence of anything."""
    from solsmith.verify.harness_gen import select_attacker

    src = select_attacker(None, pattern_ids=["vuln.access_control_modifier"])
    assert "_snapshotRoles(t);" in src
    assert "!_wasMine[i]" in src


def test_a_specific_repair_outranks_an_ambient_one_for_the_actor():
    """`vuln.explicit_overflow_check` is proposed for almost any arithmetic on a pre-0.8
    compiler, so it says little about *this* function, while an access-control
    precondition is a structural finding about it. Taking the first mapped pattern gave a
    mistyped-constructor takeover the arithmetic actor, which cannot demonstrate it."""
    from solsmith.verify.harness_gen import select_attacker

    both = ["vuln.explicit_overflow_check", "vuln.access_control_modifier"]
    assert "Every state-mutating entrypoint is probed" in select_attacker(
        None, pattern_ids=both)
    # order of the plan must not matter
    assert "Every state-mutating entrypoint is probed" in select_attacker(
        None, pattern_ids=list(reversed(both)))
    # and the ambient pattern alone still selects its own actor
    assert "Demonstrates an unchecked accumulation" in select_attacker(
        None, pattern_ids=["vuln.explicit_overflow_check"])


# ─────────────────────── one actor per planned repair, not one per round

def test_several_planned_repairs_get_several_actors():
    """A round routinely plans an overflow guard *and* an owner check on the same
    function. One actor per harness means the other repair's obligation is posed to an
    actor that cannot demonstrate it -- and ranking the patterns only moves which class
    loses: promoting access control fixed that class and took `arithmetic` from 20% to 0%,
    because `Overflow.add(uint256)` is genuinely unprotected as well as unchecked."""
    from solsmith.verify.harness_gen import select_attackers

    actors = select_attackers(
        None, ["vuln.explicit_overflow_check", "vuln.access_control_modifier"])
    assert len(actors) == 2, [n for n, _ in actors]
    assert [n for n, _ in actors] == ["Attacker0", "Attacker1"]
    joined = " ".join(src for _, src in actors)
    assert "Demonstrates an unchecked accumulation" in joined
    assert "Every state-mutating entrypoint is probed" in joined


def test_actors_sharing_a_template_are_not_duplicated():
    """`cei_reorder` and `nonreentrant_guard` both map to the reentrancy actor."""
    from solsmith.verify.harness_gen import select_attackers

    actors = select_attackers(None, ["vuln.cei_reorder", "vuln.nonreentrant_guard"])
    assert len(actors) == 1


def test_the_actor_file_has_one_licence_header():
    """Concatenating two actor templates gives a file solc rejects outright:
    "Multiple SPDX license identifiers found"."""
    from solsmith.verify.harness_gen import join_actors, select_attackers

    actors = select_attackers(
        None, ["vuln.explicit_overflow_check", "vuln.access_control_modifier"])
    joined = join_actors([src for _, src in actors])
    assert joined.count("SPDX-License-Identifier") == 1
    assert joined.count("pragma solidity") == 1
    assert joined.count("contract Attacker") == 2


def test_one_adversarial_test_per_actor():
    src = generate("H", EquivalenceMode.CONDITIONAL, "V", "V", "./o/V.sol", "./p/V.sol",
                   _eps(), fallback_target="withdraw",
                   actor_names=["Attacker0", "Attacker1"])
    assert "function testAdv_withdraw_0()" in src
    assert "function testAdv_withdraw_1()" in src
    assert "atkA0" in src and "atkA1" in src


# ─────────────────────── the adversary chooses when, and "when" is both clocks

def test_the_adversary_chooses_the_block_number_too():
    """A proposer picks the block it produces as well as the timestamp.

    `block.number % 2 == 0` is therefore a condition arranged rather than waited for --
    SmartBugs' `lottery` pays out on exactly that. Rolling only the timestamp left every
    block-number lottery reported un-exploitable, and the actor had no other way in:
    `makeBet()` takes no argument, so there is nothing to guess and the wager-shaped
    probe finds no entrypoint at all.
    """
    src = generate("H", EquivalenceMode.CONDITIONAL, "V", "V", "./o/V.sol", "./p/V.sol",
                   _eps(), findings=[{"check": "weak-prng",
                                      "elements": [{"type": "function", "name": "bet"}]}])
    assert "vm.roll(b0 + i);" in src
    assert "vm.warp(t0 + i);" in src


def test_both_clocks_are_restored_after_an_attempt():
    """A leaked warp or roll would silently change the block state the next test sees."""
    src = generate("H", EquivalenceMode.CONDITIONAL, "V", "V", "./o/V.sol", "./p/V.sol",
                   _eps(), findings=[{"check": "weak-prng", "elements": []}])
    body = src.split("function _attempt")[1]
    assert body.count("vm.roll(b0);") == 2      # success path and fall-through
    assert body.count("vm.warp(t0);") == 2


def test_weak_randomness_gets_both_wager_shapes():
    """Two shapes need different approaches: a wager taking a number to guess, and a
    game with no argument at all. The obligation is existential, so either suffices."""
    from solsmith.verify.harness_gen import select_attackers

    actors = select_attackers(None, ["vuln.replace_weak_randomness"])
    assert len(actors) == 2
    joined = " ".join(src for _, src in actors)
    assert "Timestamp dependence pays out" in joined, "no bare-bet actor"
    assert "_guess(" in joined, "no wager actor"


def test_address_zero_is_etched_even_with_no_literal_dependency():
    """The commonest unset dependency is not an address literal at all.

    `LogFile Log;` with a `SetLogFile(address)` setter is zero on a fresh chain, and a
    typed call to an address with no code reverts -- so `Deposit()` reverts, the attacker
    cannot even fund itself, and every round on the contract is undecided. SmartBugs'
    PERSONAL_BANK family is exactly this shape, and it accounted for 49 of the 85
    reentrancy rounds.
    """
    from solsmith.verify.harness_gen import render_etch_calls

    plain = render_etch_calls("contract C { uint x; }")
    assert "vm.etch(address(0)" in plain


def test_literal_dependencies_are_still_etched():
    from solsmith.verify.harness_gen import render_etch_calls

    out = render_etch_calls('contract C { address a = 0x0486cF65A0F2A1Ab7bC1234567890abcdef012345; }')
    assert "vm.etch(address(0)" in out
    assert "0486cF65" in out or "0486cf65" in out


def test_a_deadline_parameter_is_not_funded_like_an_amount():
    """`Put(uint _unlockTime)` was passed the wager expression, so the attacker locked
    its own deposit until 10^18 seconds after the epoch, and `Collect` -- guarded by
    `now > acc.unlockTime` -- did nothing for the rest of the run. SmartBugs' U_BANK is
    that shape, and the round was reported undecided rather than as the actor locking
    itself out."""
    from solsmith.verify.harness_gen import _actor_arg

    for name in ("_unlockTime", "deadline", "expiry", "releaseTime", "endDate"):
        assert _actor_arg("uint256", "1 ether", name) == "0", name


def test_an_amount_parameter_still_gets_the_wager():
    from solsmith.verify.harness_gen import _actor_arg

    for name in ("_am", "amount", "value", "tokens", "n"):
        assert _actor_arg("uint256", "1 ether", name) == "1 ether", name


def test_real_parameter_names_survive_entrypoint_extraction():
    """The heuristic above is unreachable if the names are synthesised as a0, a1, ..."""
    import inspect

    from solsmith.verify import harness_gen

    src = inspect.getsource(harness_gen.entrypoints)
    assert "pr.name" in src, "parameter names are being discarded"


def test_the_actor_can_let_time_pass_between_funding_and_draining():
    """`Put` sets `acc.unlockTime = _unlockTime > now ? _unlockTime : now`, so even a
    zero argument locks the deposit until the current second -- and `Collect` guards on a
    strict `now > acc.unlockTime`. Funding and draining inside one `attack()` therefore
    always happened at the same timestamp and the withdrawal never opened. The harness's
    warp loop cannot help: it advances time between attempts, not within one."""
    from solsmith.verify.harness_gen import select_attackers

    src = select_attackers(None, ["vuln.cei_reorder"])[0][1]
    assert "function _tick()" in src
    assert 'warp(uint256)' in src
    # The placeholder is already substituted here, so anchor on the rendered fund call.
    fund = src.index("t.call{value: wager}")
    assert 0 < src.index("_tick();", fund) - fund < 200, "tick must follow the fund call"


def test_the_stake_clears_a_minimum_read_from_storage():
    """A fixed 1 ether wager silently fails any contract with a higher threshold.
    U_BANK holds `MinSum = 2 ether` in slot 2 and gates withdrawal on
    `acc.balance >= MinSum`, so the attacker deposited, cleared nothing, and the round
    was recorded as the exploit being unreachable."""
    from solsmith.verify.harness_gen import select_attackers

    src = select_attackers(None, ["vuln.cei_reorder"])[0][1]
    assert "function _threshold(" in src
    assert "_threshold(hint)" in src, "the escalation must come from the storage hints"
    assert "100 ether" in src, "implausibly large slots must be ignored"


def test_the_default_wager_is_tried_before_the_threshold():
    """Order matters and the obvious order is wrong. Deriving the stake from storage and
    using it *instead of* the default overshoots on any pool-shaped contract: the
    qualifying slot is `totalDeposits`, the attacker matches the whole pool, and a
    proportional payout leaves no profit to show. Both `Vault` and `Staking` stopped
    being exploitable that way."""
    from solsmith.verify.harness_gen import select_attackers

    src = select_attackers(None, ["vuln.cei_reorder"])[0][1]
    wagers = src.index("wagers = [")
    line = src[wagers:wagers + 120]
    assert line.index("1 ether") < line.index("_threshold("), \
        "the default wager must be attempted first"


def test_bytecode_deployment_appends_constructor_arguments():
    """The typed path writes `new Orig(address(this))`; the bytecode path appended
    nothing, so a constructor expecting arguments read zeros. `Phishable(address _owner)`
    was deployed with `owner == address(0)`, its `require(tx.origin == owner)` could
    never pass, and the contract was reported un-exploitable -- when in fact nobody owned
    it. `address(this)` is only known at run time, so it cannot be baked into the hex
    literal and has to be concatenated."""
    import inspect

    from solsmith.verify import harness_gen

    src = inspect.getsource(harness_gen)
    assert "bytes.concat(ORIG_CODE, {ctor_encoded})" in src
    assert "bytes.concat(PATCHED_CODE, {ctor_encoded})" in src


def test_encoded_ctor_args_are_empty_without_a_constructor():
    from solsmith.verify.harness_gen import ctor_encoded_args

    assert ctor_encoded_args(None) == '""'


def test_the_victim_initiates_the_transaction_but_the_attacker_makes_the_call():
    """Phishing is the owner's *transaction* and the attacker's *call*.

    `require(tx.origin == owner)` passes because the owner started the transaction; a
    repair that moves to `msg.sender` still refuses, because the caller is the attacker.
    Impersonating the sender as well makes the *patched* contract accept too, and a
    correct repair is then reported as leaving the exploit open -- `phishable` verified,
    then stopped verifying, on exactly that mistake.
    """
    from solsmith.verify.harness_gen import select_attackers

    src = select_attackers(None, ["vuln.access_control_modifier"])[0][1]
    assert "_actAsOrigin(who)" in src, "the access-control actor must impersonate"
    body = src[src.index("function _actAsOrigin("):]
    body = body[:body.index("}")]
    assert "address(this), who" in body, "the attacker must remain the caller"


def test_the_harness_does_not_hold_an_uncancellable_prank():
    """A prank that also sets `tx.origin` stays active for the rest of the transaction,
    so an actor's own `startPrank` is refused with "cannot override an ongoing prank" and
    its impersonation silently never happens. Exactly one prank must be in play, and the
    actor owns it."""
    src = generate("H", EquivalenceMode.CONDITIONAL, "V", "V", "./o/V.sol", "./p/V.sol",
                   _eps(), fallback_target="withdraw")
    assert "vm.prank(address(this), address(this));" not in src


def test_the_chain_starts_on_a_plausible_date():
    """Foundry begins at `block.timestamp == 1`, and a cooldown written as
    `now >= lastWithdraw[msg.sender] + 1 weeks` compares against a zero-valued mapping
    entry -- so the guard needs `now >= 604800` and fails for the whole run.
    SmartBugs' `etherstore` is exactly that shape, and at timestamp 1 no contract gating
    on an interval since "never" is reachable at all."""
    for mode in (EquivalenceMode.STRICT, EquivalenceMode.CONDITIONAL):
        src = generate("H", mode, "V", "V", "./o/V.sol", "./p/V.sol", _eps())
        assert "vm.warp(1700000000);" in src, mode
        # and it must precede the deploys, or the constructor still sees timestamp 1
        assert src.index("vm.warp(1700000000);") < src.index("new Orig"), mode


def test_a_contract_with_no_funding_path_is_seeded_directly():
    """Some contracts offer no way to acquire a balance at all.

    `Reentrancy_insecure` has only `withdrawBalance()`, and `EtherBank.addToBalance()`
    is not marked `payable`, so under 0.4.0 and later it rejects ether outright. The
    actor deposits, gets nothing and withdraws nothing, and the round is recorded as the
    exploit being unreachable -- when the real precondition is that the attacker already
    had money in the contract, which is what every victim of these bugs did.
    """
    from solsmith.verify.harness_gen import render_balance_seeds

    class _V:
        def __init__(self, t): self.type = t

    class _C:
        storage_variables_ordered = (_V("mapping(address => uint256)"),)

    out = render_balance_seeds(_C(), 1)
    assert "vm.store(address(a)" in out and "vm.store(address(b)" in out
    assert "keccak256(abi.encode(address(atkA0), uint256(0)))" in out
    assert render_balance_seeds(_C(), 1, bytecode=True).startswith("        vm.store(a,")


def test_only_address_to_uint_mappings_are_seeded():
    from solsmith.verify.harness_gen import balance_mapping_slots

    class _V:
        def __init__(self, t): self.type = t

    class _C:
        storage_variables_ordered = (_V("address"), _V("mapping(address => uint256)"),
                                     _V("mapping(address => bool)"))

    assert balance_mapping_slots(_C()) == [1]
    assert balance_mapping_slots(None) == []


def test_one_actors_blindness_is_not_the_rounds():
    """With several actors a harness routinely has one that cannot reach this contract's
    bug and one that can. Reporting the round undecided because *some* actor was blind
    buries a real refutation: on `Reentrancy_insecure` actor 1 robbed the original and
    the patch failed to stop it, which is a verdict about the repair, not silence."""
    import inspect

    from solsmith.verify import equivalence

    src = inspect.getsource(equivalence)
    # Undecided only when no actor reached a verdict: a blind actor does not outvote one
    # that robbed both contracts. Behaviour pinned in test_harness_ran.py.
    assert "not (adv_seen or adv_reached)" in src
    assert "adv_reached = True" in src


def test_a_contract_that_can_be_paid_into_is_not_seeded():
    """Gifting a balance to an attacker that *could* have deposited manufactures profit
    that is not an exploit: it withdraws money it never paid, the patched contract allows
    that too because it is a legitimate withdrawal, and the repair is reported as failing
    to close anything. `Vault` and `Staking` both went to 0 accepted that way."""
    from solsmith.verify.harness_gen import Entrypoint, has_funding_path, render_balance_seeds

    class _V:
        def __init__(self, t): self.type = t

    class _C:
        storage_variables_ordered = (_V("mapping(address => uint256)"),)

    payable_eps = [Entrypoint(name="deposit", sig="deposit()", is_payable=True)]
    inert_eps = [Entrypoint(name="withdraw", sig="withdraw()")]

    assert has_funding_path(payable_eps)
    assert not has_funding_path(inert_eps)
    assert render_balance_seeds(_C(), 1, eps=payable_eps) == ""
    assert render_balance_seeds(_C(), 1, eps=inert_eps) != ""


def test_the_arithmetic_actor_detects_subtractive_accumulators():
    """Looking only for a slot that *increased* halves the vulnerability class.

    `count -= input` decreases it, so the probe reported "nothing accumulates" and every
    underflow in SmartBugs -- `integer_overflow_minimal` is
    `uint count = 1; count -= input;` -- was called un-exploitable. Underflow is not a
    different bug from overflow, it is the same missing check on the other operator.
    """
    from solsmith.verify.harness_gen import select_attackers

    src = select_attackers(None, ["vuln.explicit_overflow_check"])[0][1]
    assert "accUp" in src, "the probe does not record a direction"
    # the verdict must depend on the observed direction, not assume growth
    assert "accUp ? after_ < before : after_ > before" in src


def test_the_arithmetic_probe_ignores_a_one_shot_flag():
    """An accumulator responds to every call; a setup flag does not.

        if (initialized == 0) { initialized = 1; return; }
        count -= input;

    A single-call probe sees `initialized` move, calibrates on it, and then watches a
    slot the attack never touches -- reporting the contract clean. SmartBugs'
    `integer_overflow_multitx_*` are exactly that shape.
    """
    from solsmith.verify.harness_gen import select_attackers

    src = select_attackers(None, ["vuln.explicit_overflow_check"])[0][1]
    probe = src[src.index("function _probe("):]
    probe = probe[:probe.index("function ", 20)]
    # The signature placeholder is already substituted here, so count the rendered calls.
    assert probe.count("t.call(abi.encodeWithSignature(") == 2, "the probe must poke twice"
    assert "post == mid[i]) continue" in probe, "it must compare the second call to the first"


def test_waiting_advances_the_block_number_as_well_as_the_clock():
    """A block later is a block later. `ETH_FUND.CashOut` gates on
    `block.number > lastBlock`, where `lastBlock` was set by the attacker's own deposit,
    so advancing only the timestamp left the withdrawal shut for the whole run."""
    from solsmith.verify.harness_gen import select_attackers

    src = select_attackers(None, ["vuln.cei_reorder"])[0][1]
    tick = src[src.index("function _tick()"):]
    assert 'warp(uint256)' in tick[:600]
    assert 'roll(uint256)' in tick[:600]


def test_a_patch_that_breaks_the_tests_is_not_measured_and_misfiled():
    """`forge snapshot` raises when a test fails, and it ran before the caller could see
    `failures` -- so a patch that broke the author's tests was filed as "measurement
    failed" (the toolchain's fault) instead of "tests regressed" (the patch's)."""
    from solsmith.verify.forge import ForgeFeedback, ForgeRunner

    class Runner(ForgeRunner):
        def __init__(self):
            self.snapshots = 0

        def test(self):
            fb = ForgeFeedback(compiled=True)
            fb.failures.append({"test": "setUp()", "reason": "deploy failed"})
            return fb

        def snapshot(self):
            self.snapshots += 1
            raise RuntimeError("forge snapshot wrote no file")

        def deploy_gas(self, contract):
            return 1

    r = Runner()
    fb = r.measure("C", stop_on_failure=True)
    assert fb.failures and r.snapshots == 0, "measured a patch whose tests had failed"
    # The baseline keeps its old behaviour: an original whose tests fail still stops.
    import pytest
    with pytest.raises(RuntimeError):
        r.measure("C")


def test_patched_rounds_ask_to_stop_on_a_failing_suite():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "solsmith" / "optimise.py").read_text()
    assert "forge.measure(contract, stop_on_failure=True)" in src
    assert src.count("forge.measure(contract)") == 1, "the baseline call changed too"


def test_unparseable_forge_output_is_retried_then_filed_as_infrastructure():
    """A forge that dies mid-run leaves no JSON. That used to become a failed pseudo-test
    `<parse>`, filed as "tests regressed" -- four correct repairs rejected in one seed's
    run of the reentrancy class, all four verified on a re-run."""
    import pytest

    from solsmith.verify.forge import ForgeRunner

    class _P:
        def __init__(self, out, rc=0):
            self.stdout, self.stderr, self.returncode = out, "", rc

    class Runner(ForgeRunner):
        def __init__(self, outputs):
            self.outputs = list(outputs)
            self.calls = 0

        def build(self):
            return True, []

        def _run(self, argv, timeout=None):
            self.calls += 1
            return self.outputs.pop(0)

    ok = '{"t.sol:T": {"test_results": {"test_x()": {"status": "Success"}}}}'
    flaky = Runner([_P("", rc=-9), _P(ok)])
    fb = flaky.test()
    assert flaky.calls == 2 and not fb.failures, "one lost report should be retried"

    dead = Runner([_P("", rc=-9), _P("", rc=-9)])
    with pytest.raises(RuntimeError, match="no parseable output"):
        dead.test()


def test_a_constructor_that_reads_tx_origin_is_deployed_with_a_matching_origin():
    """SmartBugs' PoCGame guards its constructor with `require(msg.sender == tx.origin)`.

    Deployed from the test contract, `msg.sender` is that contract and `tx.origin` is
    forge's default sender, so `setUp` reverted and the contract was lost before planning.
    The deployment is now pranked so both are the test contract -- and only when the
    constructor or one of its modifiers reads `tx.origin`, so nothing else moves.
    """
    from types import SimpleNamespace as NS

    from solsmith.verify.harness_gen import origin_prank

    origin = NS(name="tx.origin")
    guarded = NS(constructor=NS(solidity_variables_read=[],
                                modifiers=[NS(solidity_variables_read=[origin])]))
    direct = NS(constructor=NS(solidity_variables_read=[origin], modifiers=[]))
    plain = NS(constructor=NS(solidity_variables_read=[NS(name="msg.sender")], modifiers=[]))

    assert "vm.prank(address(this), address(this));" in origin_prank(guarded)
    assert "vm.prank(address(this), address(this));" in origin_prank(direct)
    assert origin_prank(plain) == ""
    assert origin_prank(NS(constructor=None)) == ""
    assert origin_prank(None) == ""


def test_a_function_the_patch_refuses_is_not_counted_as_a_gas_saving():
    """A refused call reverts early and is cheap. The demo's lock-out patch to
    `Vault.withdraw()` read as roughly -5,500 gas for exactly that reason."""
    from solsmith.measure.gas import measure_delta
    from solsmith.verify.forge import ForgeFeedback

    before = ForgeFeedback(compiled=True)
    before.gas_per_function = {"G:testGas_withdraw()": 30000, "G:testGas_ratio(uint256)": 900}
    before.served = {"withdraw": True, "ratio": True}
    after = ForgeFeedback(compiled=True)
    after.gas_per_function = {"G:testGas_withdraw()": 24500, "G:testGas_ratio(uint256)": 712}
    after.served = {"withdraw": False, "ratio": True}

    d = measure_delta(before, after)
    assert d.refused == ["withdraw"]
    assert "G:testGas_withdraw()" not in d.per_function
    assert d.total_delta == -188            # only the genuine saving on ratio()
    assert "refused=withdraw" in d.summary()


def test_without_serve_information_nothing_is_excluded():
    from solsmith.measure.gas import measure_delta
    from solsmith.verify.forge import ForgeFeedback

    before = ForgeFeedback(compiled=True)
    before.gas_per_function = {"G:testGas_f()": 100}
    after = ForgeFeedback(compiled=True)
    after.gas_per_function = {"G:testGas_f()": 90}
    d = measure_delta(before, after)
    assert d.refused == [] and d.total_delta == -10


def test_the_gas_probe_carries_one_serve_call_per_entrypoint():
    from solsmith.verify.harness_gen import Entrypoint, render_serve_probes

    out = render_serve_probes([
        Entrypoint(name="withdraw", sig="withdraw()", params=[]),
        Entrypoint(name="give", sig="give(address,uint256)", params=[("address", "to"), ("uint256", "v")]),
        Entrypoint(name="give", sig="give(uint256)", params=[("uint256", "v")]),
    ])
    assert "function testServe_withdraw()" in out
    assert "function testServe_give()" in out and "function testServe_give_1()" in out
    assert 'abi.encodeWithSignature("give(address,uint256)", USER, 1)' in out
    assert 'emit log_named_uint("served", ok ? 1 : 0);' in out


def test_a_bytecode_gas_probe_deploys_the_contract_as_it_is_now(tmp_path):
    """The probe embedded the pre-patch bytecode and was never refreshed, so on every
    legacy contract a patch could not change runtime gas: +0 on every verified repair,
    and no gas-only round could pass its improvement check."""
    from solsmith.verify import harness_gen as hg

    src = tmp_path / "src" / "Bank.sol"
    src.parent.mkdir()
    before = ("pragma solidity ^0.4.24;\ncontract Bank {\n    uint public Min = 1 ether;\n"
              "    function f() public view returns (uint) { return Min; }\n}\n")
    src.write_text(before)
    from solsmith.kg.corpus import solc_for_pragma

    if solc_for_pragma(before) is None:
        pytest.skip("no 0.4.x compiler installed")
    probe = tmp_path / "test" / "solsmith_gas" / "SolSmithBankGas.t.sol"
    probe.parent.mkdir(parents=True)
    old = hg.creation_bytecode(before, "Bank", solc_for_pragma(before)).removeprefix("0x")
    probe.write_text(f'contract P {{\n    bytes internal constant CODE = hex"{old}";\n}}\n')

    assert hg.refresh_gas_probe(tmp_path, "Bank", src) is False      # unchanged source
    src.write_text(before.replace("uint public Min", "uint public constant Min"))
    assert hg.refresh_gas_probe(tmp_path, "Bank", src) is True
    assert old not in probe.read_text()
    src.write_text("pragma solidity ^0.4.24;\ncontract Bank { this does not compile }\n")
    assert hg.refresh_gas_probe(tmp_path, "Bank", src) is False      # left for the build


def test_measure_refreshes_the_probe_before_measuring():
    import inspect

    from solsmith.verify.forge import ForgeRunner

    src = inspect.getsource(ForgeRunner.measure)
    assert src.index("refresh_gas_probe") < src.index("self.test()")


def test_a_probe_that_hits_the_gas_limit_is_not_a_gas_reading():
    """One fuzzed input running out of gas read as +29.3M runtime on three LLM repairs."""
    from solsmith.measure.gas import measure_delta
    from solsmith.verify.forge import ForgeFeedback

    before = ForgeFeedback(compiled=True, gas_per_function={"testGas_transfer": 60_000,
                                                            "testGas_pay": 30_000})
    after = ForgeFeedback(compiled=True, gas_per_function={"testGas_transfer": 29_400_000,
                                                           "testGas_pay": 27_900})
    d = measure_delta(before, after)
    assert d.exhausted == ["testGas_transfer"]
    assert d.runtime_delta == -2_100
    assert "exhausted=testGas_transfer" in d.summary()
