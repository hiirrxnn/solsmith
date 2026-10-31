"""A harness that never ran is not a harness that passed.

forge reports a failed `setUp()` or `constructor()` as a result of its own and runs no
test. `_fuzz` read only `testDiff*` and `testAdv*` results, so a harness that could not be
deployed came back HOLDS, "4096 runs, no benign divergence" -- found on `smart_billions`,
whose harness had grown past the 30M deployment limit, 2026-10-28. Under STRICT that
accepts the round; under CONDITIONAL no actor succeeds, and the round is filed as an
exploit the repair failed to close.

The seeded workload's own assertion lives in `setUp`, and read as silence it inverted:
a gas rewrite that turned ordinary traffic away was accepted.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

from solsmith.verify.equivalence import EquivalenceMode, EquivalenceVerifier, Outcome

C, S = EquivalenceMode.CONDITIONAL, EquivalenceMode.STRICT


def _fuzz(results: dict, tmp_path, monkeypatch, mode=S):
    out = json.dumps({"H": {"test_results": results}})
    monkeypatch.setattr(subprocess, "run",
                        lambda *a, **k: SimpleNamespace(stdout=out, stderr="", returncode=1))
    return EquivalenceVerifier(tmp_path)._fuzz(tmp_path / "H.t.sol", mode, None)


def test_a_harness_that_could_not_be_deployed_is_inconclusive(tmp_path, monkeypatch):
    r = _fuzz({"constructor()": {"status": "Failure", "reason": "EvmError: OutOfGas"}},
              tmp_path, monkeypatch)
    assert r.outcome is Outcome.INCONCLUSIVE
    assert "constructor()" in r.detail and "OutOfGas" in r.detail


def test_a_failed_setup_is_inconclusive(tmp_path, monkeypatch):
    for mode in (S, C):
        r = _fuzz({"setUp()": {"status": "Failure", "reason": "deploy failed"}},
                  tmp_path, monkeypatch, mode)
        assert r.outcome is Outcome.INCONCLUSIVE, mode


def test_a_seeded_call_the_patch_refuses_is_a_lockout(tmp_path, monkeypatch):
    """`assertEq(sa, sb)`: "true != false" is the original serving a benign caller the
    patch turned away. On `WhaleGiveaway2` the rule library put an owner check on
    `redeem()`, the seed's own call; main's artefact filed it "exploit not closed"."""
    for mode in (S, C):
        r = _fuzz({"setUp()": {"status": "Failure",
                               "reason": "seed divergence: true != false"}},
                  tmp_path, monkeypatch, mode)
        assert r.outcome is Outcome.VIOLATED
        assert r.counterexample["locked_out"] is True


def test_a_seeded_call_only_the_patch_serves_is_a_benign_divergence(tmp_path, monkeypatch):
    r = _fuzz({"setUp()": {"status": "Failure",
                           "reason": "seed divergence: false != true"}},
              tmp_path, monkeypatch)
    assert r.outcome is Outcome.VIOLATED
    assert r.counterexample["locked_out"] is False


def test_no_differential_test_at_all_is_inconclusive(tmp_path, monkeypatch):
    r = _fuzz({}, tmp_path, monkeypatch)
    assert r.outcome is Outcome.INCONCLUSIVE and r.detail == "no differential test ran"


def test_a_harness_that_ran_still_holds(tmp_path, monkeypatch):
    r = _fuzz({"testDiff_f(uint256)": {"status": "Success"}}, tmp_path, monkeypatch)
    assert r.outcome is Outcome.HOLDS


# ------------------------------------------------------------------ the adversarial half
#
# Only "patched contract remains exploitable" says an actor robbed the original and the
# patch did not stop it. Every other failure was read the same way, so an actor that ran
# out of gas before its first assertion filed the round as a vacuous repair: three of
# `EtherLotto.play`'s four actors died of `EvmError: OutOfGas` in the timestamp sweep.

_BENIGN = {"testDiff_f()": {"status": "Success"}}


def _adv(actors: dict, tmp_path, monkeypatch):
    return _fuzz({**_BENIGN, **actors}, tmp_path, monkeypatch, C).counterexample


def test_an_actor_out_of_gas_is_not_evidence_the_exploit_survived(tmp_path, monkeypatch):
    ce = _adv({"testAdv_f_0()": {"status": "Failure", "reason": "EvmError: OutOfGas"},
               "testAdv_f_1()": {"status": "Failure",
                                 "reason": "original was not exploitable: repair is vacuous"}},
              tmp_path, monkeypatch)
    assert ce == {"adversarial_divergence": False, "adversarial_blind": True}


def test_every_actor_out_of_gas_is_undecided(tmp_path, monkeypatch):
    ce = _adv({"testAdv_f_0()": {"status": "Failure", "reason": "EvmError: OutOfGas"}},
              tmp_path, monkeypatch)
    assert ce["adversarial_blind"] is True


def test_no_actor_at_all_is_undecided(tmp_path, monkeypatch):
    assert _adv({}, tmp_path, monkeypatch)["adversarial_blind"] is True


def test_an_actor_that_robbed_both_contracts_refutes_the_repair(tmp_path, monkeypatch):
    ce = _adv({"testAdv_f_0()": {"status": "Failure",
                                 "reason": "patched contract remains exploitable"},
               "testAdv_f_1()": {"status": "Failure", "reason": "EvmError: OutOfGas"}},
              tmp_path, monkeypatch)
    assert ce == {"adversarial_divergence": False, "adversarial_blind": False}


def test_the_bucket_follows(tmp_path, monkeypatch):
    from scripts.run_corpus import _bucket
    from solsmith.verify.equivalence import EquivalenceReport

    def bucket(actors):
        t2 = _fuzz({**_BENIGN, **actors}, tmp_path, monkeypatch, C)
        rep = EquivalenceReport(mode=C, benign_equivalent=True, adversarial_divergent=False,
                                adversarial_blind=t2.counterexample["adversarial_blind"])
        rep.tiers.append(t2)
        return _bucket(f"equivalence not established: {rep.summary()}")

    oog = {"testAdv_f_0()": {"status": "Failure", "reason": "EvmError: OutOfGas"}}
    robbed = {"testAdv_f_0()": {"status": "Failure",
                                "reason": "patched contract remains exploitable"}}
    assert bucket(oog) == "equivalence: actor blind (undecided)"
    assert bucket(robbed) == "equivalence: exploit not closed"


# ------------------------------------------------------------------ the reason recorded

def test_the_summary_names_the_tier_that_declined(tmp_path, monkeypatch):
    """Tier 1 is recorded first and always has a detail, so "the first tier with a
    detail" was always tier 1: PandaCore's 17 rounds read `t1_static='introduced=0 ...'`
    and never said the harness could not be deployed."""
    from solsmith.verify.equivalence import EquivalenceReport, Tier, TierResult

    rep = EquivalenceReport(mode=C)
    rep.tiers.append(TierResult(Tier.T1_STATIC, Outcome.INCONCLUSIVE,
                                detail="introduced=0 (high/med=0), resolved=0, unchanged=4"))
    rep.tiers.append(_fuzz({"constructor()": {"status": "Failure",
                                              "reason": "EvmError: OutOfGas"}},
                           tmp_path, monkeypatch, C))
    s = rep.summary()
    assert "t2_fuzz=" in s and "OutOfGas" in s and "t1_static" not in s


# ------------------------------------------------------------------ the seeded workload

def test_each_seed_call_is_funded_and_named():
    from solsmith.verify.harness_gen import Entrypoint, render_seed_calls

    eps = [Entrypoint(name=n, sig=f"{n}()", is_payable=True) for n in ("a", "b", "c")]
    seed = render_seed_calls(eps)
    assert seed.count("vm.deal(BENIGN, 20 ether);\n        vm.prank(BENIGN);") == 6
    assert seed.rstrip().endswith("vm.deal(BENIGN, 100 ether);")
    assert '"seed divergence: b()"' in seed


JAR = """// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.20;
contract Jar {
    uint256 public total;
    function fill() public payable { total += msg.value; }
    function top() public payable { total += msg.value; }
    function tip() public payable { total += msg.value; }
}
"""


def test_three_payable_entrypoints_do_not_run_the_seed_dry(tmp_path):
    """Six seed calls of 20 ether out of one 100-ether purse: the sixth -- the *patched*
    contract's `tip()` -- failed `OutOfFunds`, and an unchanged contract was refused."""
    import shutil

    import pytest

    if shutil.which("forge") is None:
        pytest.skip("forge not installed")
    from slither import Slither

    from solsmith.scaffold import make_project
    from solsmith.verify import harness_gen as hg
    from solsmith.verify.equivalence import ComparisonPolicy

    root = make_project(tmp_path / "p", JAR, "Jar.sol")
    try:
        jar = next(c for c in Slither(str(root / "src" / "Jar.sol")).contracts
                   if c.name == "Jar")
    except Exception as exc:                                     # noqa: BLE001
        pytest.skip(f"slither could not compile the fixture: {exc}")
    harness = hg.synthesise(root / "test" / "solsmith", "Jar", S, JAR, JAR, jar, [])
    r = EquivalenceVerifier(root, fuzz_runs=64)._fuzz(
        harness.relative_to(root), S, ComparisonPolicy())
    assert r.outcome is Outcome.HOLDS, r.detail


# ------------------------------------------------------------------ the pair as an argument

def test_address_arguments_never_name_the_contracts_under_test():
    """The fuzzer drew the original's own address as `approveAndCall`'s `_spender`, so the
    original called itself and the patch called the original: not the same input."""
    from solsmith.verify import harness_gen as hg
    from solsmith.verify.harness_gen import Entrypoint

    ep = Entrypoint(name="approveAndCall", sig="approveAndCall(address,uint256,bytes)",
                    params=[("address", "_spender"), ("uint256", "_value"),
                            ("bytes", "_extraData")])
    want = "vm.assume(!_mirrored(p__spender));"
    for mode in (S, C):
        assert hg.render_diff_tests([ep], mode).count(want) == 1
    assert hg.render_check_tests([ep]).count(want) == 2       # the twin and its witness
    plain = Entrypoint(name="f", sig="f(uint256)", params=[("uint256", "n")])
    assert "vm.assume(p_n" not in hg.render_diff_tests([plain], S)


def test_the_attackers_are_mirrored_too():
    """`atkA0` is credited in the original's balances and `atkB0` in the patch's, so
    `EtherBank.getBalance(atkB0)` answered 0 from one and 10 ether from the other."""
    from solsmith.verify import harness_gen as hg

    helper = hg.render_actor_fields(2)
    for x in ("a", "b", "atkA0", "atkB0", "atkA1", "atkB1"):
        assert f"p == address({x})" in helper
    for template in (hg._STRICT_TEMPLATE, hg._BYTECODE_STRICT):   # no actors, nor in twins
        assert "function _mirrored(address p)" in template


POKE = """// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.20;
contract Poke {
    event Pinged(address indexed from);
    function ping() external { emit Pinged(msg.sender); }
    function poke(address t) external { Poke(t).ping(); }
}
"""


def test_an_unchanged_contract_that_calls_its_argument_holds(tmp_path):
    import shutil

    import pytest

    if shutil.which("forge") is None:
        pytest.skip("forge not installed")
    from slither import Slither

    from solsmith.scaffold import make_project
    from solsmith.verify import harness_gen as hg
    from solsmith.verify.equivalence import ComparisonPolicy

    root = make_project(tmp_path / "p", POKE, "Poke.sol")
    try:
        poke = next(c for c in Slither(str(root / "src" / "Poke.sol")).contracts
                    if c.name == "Poke")
    except Exception as exc:                                     # noqa: BLE001
        pytest.skip(f"slither could not compile the fixture: {exc}")
    harness = hg.synthesise(root / "test" / "solsmith", "Poke", S, POKE, POKE, poke, [])
    r = EquivalenceVerifier(root, fuzz_runs=4096)._fuzz(
        harness.relative_to(root), S, ComparisonPolicy())
    assert r.outcome is Outcome.HOLDS, r.detail


BANK = """// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.20;
contract Bank {
    mapping(address => uint256) public balances;
    function credit(uint256 v) external { balances[msg.sender] += v; }
    function getBalance(address u) external view returns (uint256) { return balances[u]; }
}
"""


def test_an_attacker_is_never_a_differential_input(tmp_path):
    """With no payable way in, the harness credits `atkA0` in the original's `balances`
    and `atkB0` in the patch's, so `getBalance(atkB0)` answers differently on each side.

    Asked concretely, not left to the fuzzer: whether a campaign draws `atkB0` depends on
    the seed and the harness, and on this fixture 4096 runs never did -- on `EtherBank`
    they did, once the pair's own exclusion had shifted the sequence."""
    import shutil
    import subprocess as sp

    import pytest

    if shutil.which("forge") is None:
        pytest.skip("forge not installed")
    from slither import Slither

    from solsmith.scaffold import make_project
    from solsmith.verify import harness_gen as hg

    root = make_project(tmp_path / "p", BANK, "Bank.sol")
    try:
        bank = next(c for c in Slither(str(root / "src" / "Bank.sol")).contracts
                    if c.name == "Bank")
    except Exception as exc:                                     # noqa: BLE001
        pytest.skip(f"slither could not compile the fixture: {exc}")
    harness = hg.synthesise(root / "test" / "solsmith", "Bank", C, BANK, BANK, bank, [],
                            pattern_ids=["vuln.explicit_overflow_check"])
    source = harness.read_text()
    assert "abi.encode(address(atkB0), uint256(0))" in source       # credited in `b` only
    end = source.rindex("}")
    harness.write_text(source[:end] + """    function testProbe_attackerAsArgument() public {
        (bool ok, bytes memory err) = address(this).call(
            abi.encodeWithSignature("testDiff_getBalance(address)", address(atkB0)));
        assertTrue(ok || keccak256(err) == keccak256("FOUNDRY::ASSUME"), "compared");
    }
}
""")
    out = sp.run(["forge", "test", "--match-test", "testProbe_", "--json"], cwd=root,
                 capture_output=True, text=True, check=False)
    results = {n: r for suite in json.loads(out.stdout).values()
               for n, r in suite["test_results"].items()}
    assert results["testProbe_attackerAsArgument()"]["status"] == "Success", results


# ------------------------------------------------------------------ a credited depositor

SHARED_BANK = """// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.20;
contract Bank {
    mapping(address => uint256) public balances;
    function withdraw() external {
        uint256 amount = balances[msg.sender];
        (bool ok, ) = msg.sender.call{value: amount}("");
        require(ok);
        balances[msg.sender] = 0;
    }
}
"""


def _bank_report(tmp_path, patched: str):
    """The shape of `EtherBank`: no payable way in, no `require` on the amount."""
    import shutil

    import pytest

    if shutil.which("forge") is None:
        pytest.skip("forge not installed")
    from slither import Slither

    from solsmith.scaffold import make_project
    from solsmith.verify import harness_gen as hg
    from solsmith.verify.equivalence import ComparisonPolicy

    root = make_project(tmp_path / "p", SHARED_BANK, "Bank.sol")
    try:
        bank = next(c for c in Slither(str(root / "src" / "Bank.sol")).contracts
                    if c.name == "Bank")
    except Exception as exc:                                     # noqa: BLE001
        pytest.skip(f"slither could not compile the fixture: {exc}")
    findings = [{"detector": "reentrancy-eth", "target": "Bank.withdraw()", "fn": "withdraw"}]
    harness = hg.synthesise(root / "test" / "solsmith", "Bank", C, SHARED_BANK, patched,
                            bank, findings, drain_hint="withdraw()",
                            pattern_ids=["vuln.cei_reorder"])
    return EquivalenceVerifier(root, fuzz_runs=32)._fuzz(
        harness.relative_to(root), C, ComparisonPolicy())


def test_a_credited_actor_robs_the_original_and_a_correct_reorder_stops_it(tmp_path):
    """Refused deposit, then a real drain; and after the reorder the nested call pays 0
    and returns ok, which must not read as the patch remaining exploitable."""
    fixed = SHARED_BANK.replace("""        (bool ok, ) = msg.sender.call{value: amount}("");
        require(ok);
        balances[msg.sender] = 0;
""", """        balances[msg.sender] = 0;
        (bool ok, ) = msg.sender.call{value: amount}("");
        require(ok);
""")
    r = _bank_report(tmp_path, fixed)
    assert r.outcome is Outcome.HOLDS, r.detail
    assert r.counterexample == {"adversarial_divergence": True, "adversarial_blind": False}


def test_an_unpatched_bank_is_robbed_on_both_sides(tmp_path):
    r = _bank_report(tmp_path, SHARED_BANK)
    assert r.counterexample == {"adversarial_divergence": False, "adversarial_blind": False}


# ------------------------------------------------------------------ a refusal, in words

def _refused(tier_results, mode=S, **fields):
    from solsmith.verify.equivalence import EquivalenceReport

    rep = EquivalenceReport(mode=mode, **fields)
    rep.tiers.extend(tier_results)
    return rep.explain()


def test_a_lockout_says_who_was_refused():
    from solsmith.verify.equivalence import Tier, TierResult

    why = _refused([TierResult(Tier.T2_FUZZ, Outcome.VIOLATED, counterexample={
        "reason": "seed divergence: GetFreebie(): true != false", "locked_out": True})],
        mode=C, locked_out=True, benign_equivalent=False)
    assert why.endswith("served GetFreebie() and the patch refused it")
    why = _refused([TierResult(Tier.T2_FUZZ, Outcome.VIOLATED, counterexample={
        "test": "testDiffLockout_setMinter()", "reason": "repair locked an honest caller out",
        "locked_out": True})], mode=C, locked_out=True, benign_equivalent=False)
    assert why.endswith("served setMinter() and the patch refused it")


def test_a_symbolic_refutation_says_fuzzing_missed_it_and_gives_the_input():
    from solsmith.verify.equivalence import Tier, TierResult

    why = _refused([TierResult(Tier.T3_SYMBOLIC, Outcome.VIOLATED,
                               counterexample={"halmos": (
                                   "p_sx_time_uint256_1b0cafc_00 = 0x70000000 "
                                   "p_sx_value_uint256_574c689_00 = 0x0a")})],
                   benign_equivalent=False)
    assert "tier 3" in why and why.endswith("time=0x70000000, value=0x0a")


def test_a_benign_divergence_gives_the_input():
    from solsmith.verify.equivalence import Tier, TierResult

    why = _refused([TierResult(Tier.T2_FUZZ, Outcome.VIOLATED, counterexample={
        "reason": "returndata divergence", "counterexample": {"Single": {"args": "7, 0xAb"}}})],
        benign_equivalent=False)
    assert "returndata divergence" in why and "7, 0xAb" in why


def test_undecided_is_not_worded_as_a_refutation():
    from solsmith.verify.equivalence import Tier, TierResult

    why = _refused([TierResult(Tier.T2_FUZZ, Outcome.HOLDS)], mode=C, benign_equivalent=True,
                   adversarial_divergent=False, adversarial_blind=True)
    assert why.startswith("undecided")


def test_a_verified_round_has_nothing_to_explain():
    from solsmith.verify.equivalence import Tier, TierResult

    assert _refused([TierResult(Tier.T2_FUZZ, Outcome.HOLDS)], benign_equivalent=True) == ""


# ------------------------------------------------------------------ public state in the probe

def test_the_gas_probe_reads_public_value_state():
    from types import SimpleNamespace as NS

    from solsmith.verify import harness_gen as hg
    from solsmith.verify.harness_gen import Entrypoint

    var = lambda n, t, vis="public": NS(name=n, type=t, visibility=vis)
    target = NS(state_variables=[
        var("factory", "address"), var("total", "uint256"), var("hidden", "uint256", "private"),
        var("balances", "mapping(address => uint256)"), var("list", "uint256[]"),
        var("taken", "uint256"), var("label", "string")])
    got = hg.getter_entrypoints(target, [Entrypoint(name="taken", sig="taken()")])
    assert [e.sig for e in got] == ["factory()", "total()"]


def test_an_immutable_getter_is_measured_as_cheaper(tmp_path):
    """`address public factory` to `immutable` touches no function, so a probe over the
    functions alone reads +0 and a correct rewrite is refused as no improvement."""
    import shutil

    import pytest

    if shutil.which("forge") is None:
        pytest.skip("forge not installed")
    from slither import Slither

    from solsmith.measure.gas import measure_delta
    from solsmith.optimise import _write_gas_probe
    from solsmith.scaffold import make_project
    from solsmith.verify.forge import ForgeRunner

    plain = ("// SPDX-License-Identifier: UNLICENSED\npragma solidity ^0.8.20;\n"
             "contract F {\n    address public factory;\n"
             "    constructor() { factory = msg.sender; }\n"
             "    function ping() external pure returns (uint256) { return 1; }\n}\n")
    root = make_project(tmp_path / "p", plain, "F.sol")
    try:
        target = next(c for c in Slither(str(root / "src" / "F.sol")).contracts
                      if c.name == "F")
    except Exception as exc:                                     # noqa: BLE001
        pytest.skip(f"slither could not compile the fixture: {exc}")
    _write_gas_probe(root, "F", None, SimpleNamespace(contracts=[target]))
    forge = ForgeRunner(root, contract_source=Path("src") / "F.sol")
    before = forge.measure("F")
    (root / "src" / "F.sol").write_text(plain.replace("public factory", "public immutable factory"))
    after = forge.measure("F")
    gas = measure_delta(before, after)
    assert gas.improved and gas.runtime_delta < -1000, gas.summary()


# ------------------------------------------------------------------ what a pasted contract gets

def test_a_low_level_call_is_checked_in_the_form_its_compiler_takes():
    from solsmith.agents.patcher import DeterministicPatcher as D

    src = ("pragma solidity {v};\ncontract C {{\n    function f(address t) public {{\n"
           "        {call};\n    }}\n}}\n")
    old = D._check_return_value(src.format(v="^0.4.24", call='t.call.value(1)("")'), "f", "C")
    assert 'require(t.call.value(1)(""));' in old
    new = D._check_return_value(src.format(v="^0.5.0", call='t.call.value(1)("")'), "f", "C")
    assert '(bool solsmithOk, ) = t.call.value(1)("");' in new and "require(solsmithOk);" in new
    now = D._check_return_value(src.format(v="^0.8.20", call='t.call{value: 1}("")'), "f", "C")
    assert '(bool solsmithOk, ) = t.call{value: 1}("");' in now
    sent = D._check_return_value(src.format(v="^0.5.0", call="t.send(1)"), "f", "C")
    assert "require(t.send(1));" in sent


def test_a_source_with_nothing_to_deploy_says_so(tmp_path):
    import shutil

    import pytest

    if shutil.which("forge") is None:
        pytest.skip("forge not installed")
    from solsmith.optimise import optimise

    path = tmp_path / "Input.sol"
    path.write_text("pragma solidity ^0.8.20;\ninterface I { function f() external; }\n")
    with pytest.raises(RuntimeError, match="nothing to optimise"):
        optimise(path, patcher_kind="deterministic")


def test_a_strict_harness_credits_no_actor_it_does_not_have(tmp_path):
    """A balance mapping and no payable function: `list_dos`'s gas rounds failed to compile
    on `atkA0`, which only a CONDITIONAL harness declares."""
    import shutil

    import pytest

    if shutil.which("forge") is None:
        pytest.skip("forge not installed")
    from slither import Slither

    from solsmith.scaffold import make_project
    from solsmith.verify import harness_gen as hg
    from solsmith.verify.equivalence import ComparisonPolicy

    root = make_project(tmp_path / "p", SHARED_BANK, "Bank.sol")
    try:
        bank = next(c for c in Slither(str(root / "src" / "Bank.sol")).contracts
                    if c.name == "Bank")
    except Exception as exc:                                     # noqa: BLE001
        pytest.skip(f"slither could not compile the fixture: {exc}")
    harness = hg.synthesise(root / "test" / "solsmith", "Bank", S, SHARED_BANK, SHARED_BANK,
                            bank, [])
    assert "atkA0" not in harness.read_text()
    r = EquivalenceVerifier(root, fuzz_runs=32)._fuzz(
        harness.relative_to(root), S, ComparisonPolicy())
    assert r.outcome is Outcome.HOLDS, r.detail


# ------------------------------------------------------------------ a payee that is not the actor

STORED_PAYEE = """// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.20;
contract Fund {
    address public beneficiary;
    uint256 public released;
    constructor() { beneficiary = msg.sender; }
    function release() external {
        require(msg.sender == beneficiary);
        (bool ok, ) = beneficiary.call{value: 1 ether}("");
        ok;
        released += 1 ether;
    }
}
"""

LITERAL_PAYEE = """// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.20;
contract Tip {
    uint256 public tips;
    function tip() external payable {
        address house = 0xC8A60C51967F4022BF9424C337e9c6F0bD220E1C;
        (bool ok, ) = house.call{value: msg.value}("");
        ok;
        tips += 1;
    }
}
"""


def _adversarial(tmp_path, name, src, patched):
    import shutil

    import pytest

    if shutil.which("forge") is None:
        pytest.skip("forge not installed")
    from slither import Slither

    from solsmith.scaffold import make_project
    from solsmith.verify import harness_gen as hg
    from solsmith.verify.equivalence import ComparisonPolicy

    root = make_project(tmp_path / "p", src, f"{name}.sol")
    try:
        target = next(c for c in Slither(str(root / "src" / f"{name}.sol")).contracts
                      if c.name == name)
    except Exception as exc:                                     # noqa: BLE001
        pytest.skip(f"slither could not compile the fixture: {exc}")
    fn = "release()" if name == "Fund" else "tip()"
    harness = hg.synthesise(root / "test" / "solsmith", name, C, src, patched, target, [],
                            drain_hint=fn, pattern_ids=["vuln.check_return_value"])
    return EquivalenceVerifier(root, fuzz_runs=32)._fuzz(
        harness.relative_to(root), C, ComparisonPolicy())


CHECKED = ("        ok;\n", "        require(ok);\n")


def test_a_stored_payee_that_refuses_is_noticed_only_by_the_checked_patch(tmp_path):
    r = _adversarial(tmp_path, "Fund", STORED_PAYEE, STORED_PAYEE.replace(*CHECKED))
    assert r.outcome is Outcome.HOLDS, r.detail
    assert r.counterexample == {"adversarial_divergence": True, "adversarial_blind": False}


def test_a_stored_payee_robs_an_unpatched_contract_on_both_sides(tmp_path):
    r = _adversarial(tmp_path, "Fund", STORED_PAYEE, STORED_PAYEE)
    assert r.counterexample == {"adversarial_divergence": False, "adversarial_blind": False}


def test_a_literal_payee_that_refuses_is_noticed_only_by_the_checked_patch(tmp_path):
    r = _adversarial(tmp_path, "Tip", LITERAL_PAYEE, LITERAL_PAYEE.replace(*CHECKED))
    assert r.outcome is Outcome.HOLDS, r.detail
    assert r.counterexample == {"adversarial_divergence": True, "adversarial_blind": False}


def test_a_contract_that_never_pays_its_stored_party_shows_nothing(tmp_path):
    """No attempt established, so `reported` alone proves nothing: undecided, not robbed."""
    idle = STORED_PAYEE.replace("""        (bool ok, ) = beneficiary.call{value: 1 ether}("");
        ok;
""", "")
    r = _adversarial(tmp_path, "Fund", idle, idle)
    assert r.counterexample == {"adversarial_divergence": False, "adversarial_blind": True}


# ------------------------------------------------------------------ a bound that is not monotonic

BATCH = """// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.20;
contract Token {
    mapping(address => uint256) public balances;
    function batch(address[] calldata to, uint256 value) external {
        uint256 cnt = to.length;
        uint256 amount;
        unchecked { amount = cnt * value; }
        require(cnt > 0 && value > 0 && balances[msg.sender] >= amount);
        balances[msg.sender] -= amount;
        for (uint256 i = 0; i < cnt; i++) balances[to[i]] += value;
    }
}
"""


def _overflow(tmp_path, src, patched, fn):
    import shutil

    import pytest

    if shutil.which("forge") is None:
        pytest.skip("forge not installed")
    from slither import Slither

    from solsmith.scaffold import make_project
    from solsmith.verify import harness_gen as hg
    from solsmith.verify.equivalence import ComparisonPolicy

    root = make_project(tmp_path / "p", src, "Token.sol")
    try:
        target = next(c for c in Slither(str(root / "src" / "Token.sol")).contracts
                      if c.name == "Token")
    except Exception as exc:                                     # noqa: BLE001
        pytest.skip(f"slither could not compile the fixture: {exc}")
    harness = hg.synthesise(root / "test" / "solsmith", "Token", C, src, patched, target, [],
                            drain_hint=fn, pattern_ids=["vuln.explicit_overflow_check"])
    return EquivalenceVerifier(root, fuzz_runs=32)._fuzz(
        harness.relative_to(root), C, ComparisonPolicy())


def test_a_multiplication_that_wraps_past_its_check_is_shown_and_closed(tmp_path):
    fixed = BATCH.replace("        unchecked { amount = cnt * value; }\n",
                          "        amount = cnt * value;\n")
    r = _overflow(tmp_path, BATCH, fixed, "batch(address[],uint256)")
    assert r.counterexample == {"adversarial_divergence": True, "adversarial_blind": False}


def test_the_same_wrap_robs_an_unpatched_contract_on_both_sides(tmp_path):
    r = _overflow(tmp_path, BATCH, BATCH, "batch(address[],uint256)")
    assert r.counterexample == {"adversarial_divergence": False, "adversarial_blind": False}


def test_a_function_that_takes_any_amount_is_not_a_wrap(tmp_path):
    """Served at both: a faucet, whatever else is wrong with it."""
    faucet = """// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.20;
contract Token {
    mapping(address => uint256) public balances;
    function mint(uint256 v) external { balances[msg.sender] = v; }
}
"""
    r = _overflow(tmp_path, faucet, faucet, "mint(uint256)")
    assert r.counterexample == {"adversarial_divergence": False, "adversarial_blind": True}


def test_the_overflow_rule_guards_a_product():
    from solsmith.agents.patcher import DeterministicPatcher as D

    src = ("pragma solidity ^0.4.24;\ncontract C {{\n    uint256 public n;\n"
           "    function f(uint256 cnt, uint256 v) public {{\n        {body}\n    }}\n}}\n")
    decl = D._guard_overflow(src.format(body="uint256 amount = uint256(cnt) * v;"), "f", "C")
    assert "require(uint256(cnt) == 0 || (uint256(cnt) * v) / uint256(cnt) == v);" in decl
    assert decl.index("require(") < decl.index("uint256 amount")
    compound = D._guard_overflow(src.format(body="n *= v;"), "f", "C")
    assert "require(n == 0 || (n * v) / n == v);" in compound
    power = src.format(body="n = cnt ** v;")
    assert D._guard_overflow(power, "f", "C") == power


def test_the_overflow_rule_moves_past_a_statement_already_guarded():
    """`insecure_transfer`: its `-=` is checked, and the labelled `+=` is the next line."""
    from solsmith.agents.patcher import DeterministicPatcher as D

    src = ("pragma solidity ^0.4.24;\ncontract C {\n    mapping(address => uint) b;\n"
           "    function t(address to, uint v) public {\n"
           "        require(b[msg.sender] >= v);\n        b[msg.sender] -= v;\n"
           "        b[to] += v;\n    }\n}\n")
    out = D._guard_overflow(src, "t", "C")
    assert "require(b[to] + v >= b[to]);" in out
    assert out.count("require(b[msg.sender] >= v);") == 1
    assert D._guard_overflow(out, "t", "C") == out                # nothing left to guard


def test_the_overflow_rule_guards_a_declared_difference():
    from solsmith.agents.patcher import DeterministicPatcher as D

    src = ("pragma solidity ^0.4.24;\ncontract C {\n    uint public count = 1;\n"
           "    function run(uint input) public {\n        uint res = count - input;\n"
           "    }\n}\n")
    assert "require(count >= input);" in D._guard_overflow(src, "run", "C")


# ------------------------------------------------------------------ a local that points at slot 0

REGISTRAR = """pragma solidity ^0.4.24;
contract Registrar {
    bool public unlocked = false;
    struct Record { bytes32 name; address mapped; }
    mapping(bytes32 => address) public resolve;
    function register(bytes32 _name, address _mapped) public {
        Record newRecord;
        newRecord.name = _name;
        newRecord.mapped = _mapped;
        resolve[_name] = _mapped;
        require(unlocked);
    }
}
"""


def _storage_round(tmp_path, patched):
    import shutil

    import pytest

    if shutil.which("forge") is None:
        pytest.skip("forge not installed")
    from slither import Slither

    from solsmith.scaffold import make_project
    from solsmith.verify import harness_gen as hg
    from solsmith.verify.equivalence import ComparisonPolicy

    root = make_project(tmp_path / "p", REGISTRAR, "Registrar.sol")
    try:
        target = next(c for c in Slither(str(root / "src" / "Registrar.sol")).contracts
                      if c.name == "Registrar")
    except Exception as exc:                                     # noqa: BLE001
        pytest.skip(f"slither could not compile the fixture: {exc}")
    ids = ["vuln.memory_for_local"]
    harness = hg.synthesise(root / "test" / "solsmith", "Registrar", C, REGISTRAR, patched,
                            target, [], drain_hint="register(bytes32,address)", pattern_ids=ids)
    return EquivalenceVerifier(root, fuzz_runs=64)._fuzz(
        harness.relative_to(root), C, ComparisonPolicy.for_plan(ids))


def test_the_rule_gives_a_struct_local_a_location_and_leaves_values_alone():
    from solsmith.agents.patcher import DeterministicPatcher as D

    out = D._memory_for_local(REGISTRAR, "register", "Registrar")
    assert "Record memory newRecord = Record(bytes32(0), address(0));" in out
    plain = "pragma solidity ^0.4.24;\ncontract C {\n    function f() public {\n        uint x;\n    }\n}\n"
    assert D._memory_for_local(plain, "f", "C") == plain


def test_the_fact_sees_the_pointer_and_not_a_named_one():
    from types import SimpleNamespace as NS

    from solsmith.kg.facts import FactExtractor

    fact = FactExtractor._uninitialised_pointer
    assert fact(NS(local_variables=[NS(is_storage=True, initialized=False)]))
    assert not fact(NS(local_variables=[NS(is_storage=True, initialized=True)]))
    assert not fact(NS(local_variables=[NS(is_storage=False, initialized=False)]))


def test_a_local_that_sets_its_own_permission_is_shown_and_closed(tmp_path):
    from solsmith.agents.patcher import DeterministicPatcher as D

    r = _storage_round(tmp_path, D._memory_for_local(REGISTRAR, "register", "Registrar"))
    assert r.outcome is Outcome.HOLDS, r.detail
    assert r.counterexample == {"adversarial_divergence": True, "adversarial_blind": False}


def test_the_alias_robs_an_unpatched_contract_on_both_sides(tmp_path):
    r = _storage_round(tmp_path, REGISTRAR)
    assert r.counterexample == {"adversarial_divergence": False, "adversarial_blind": False}


def test_a_low_slot_written_legitimately_is_not_the_exploit(tmp_path):
    """`stamp` writes slot 1 on every call, and not with anything the caller chose."""
    import shutil

    import pytest

    if shutil.which("forge") is None:
        pytest.skip("forge not installed")
    from slither import Slither

    from solsmith.scaffold import make_project
    from solsmith.verify import harness_gen as hg
    from solsmith.verify.equivalence import ComparisonPolicy

    src = ("pragma solidity ^0.4.24;\ncontract Log {\n    uint public a = 1;\n"
           "    uint public stamped;\n    function stamp(uint v) public {\n"
           "        require(v > 0);\n        stamped = now;\n    }\n}\n")
    root = make_project(tmp_path / "p", src, "Log.sol")
    try:
        target = next(c for c in Slither(str(root / "src" / "Log.sol")).contracts
                      if c.name == "Log")
    except Exception as exc:                                     # noqa: BLE001
        pytest.skip(f"slither could not compile the fixture: {exc}")
    ids = ["vuln.memory_for_local"]
    harness = hg.synthesise(root / "test" / "solsmith", "Log", C, src, src, target, [],
                            drain_hint="stamp(uint256)", pattern_ids=ids)
    r = EquivalenceVerifier(root, fuzz_runs=32)._fuzz(
        harness.relative_to(root), C, ComparisonPolicy.for_plan(ids))
    assert r.counterexample == {"adversarial_divergence": False, "adversarial_blind": True}


def test_a_struct_with_no_plain_zero_is_left_alone():
    from solsmith.agents.patcher import DeterministicPatcher as D

    src = ("pragma solidity ^0.4.24;\ncontract C {\n    struct S { mapping(address => uint) m; }\n"
           "    function f() public {\n        S s;\n    }\n}\n")
    assert D._memory_for_local(src, "f", "C") == src


def test_a_product_that_falls_as_its_input_grows_is_a_wrap(tmp_path):
    """No bound to slip past: `count *= input` is served at every size, and 2^255 takes
    it to 0 where 2^128 had raised it."""
    mul = """// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.20;
contract Token {
    uint256 public count = 2;
    function run(uint256 input) external { unchecked { count *= input; } }
}
"""
    fixed = mul.replace("unchecked { count *= input; }", "count *= input;")
    r = _overflow(tmp_path, mul, fixed, "run(uint256)")
    assert r.counterexample == {"adversarial_divergence": True, "adversarial_blind": False}


def test_a_repair_that_stops_paying_has_closed_nothing(tmp_path):
    """Only the owner can call it, so the ordinary-user probe is refused on both sides and
    sees nothing. Nothing is reported, so nothing is hidden, and without asking whether the
    patch still pays this read as the exploit closed."""
    broken = STORED_PAYEE.replace("        require(msg.sender == beneficiary);\n",
                                  "        require(msg.sender == beneficiary);\n"
                                  "        require(released > 1000 ether);\n")
    r = _adversarial(tmp_path, "Fund", STORED_PAYEE, broken)
    assert r.counterexample == {"adversarial_divergence": False, "adversarial_blind": True}


def test_returning_false_is_reporting_the_failure(tmp_path):
    """`if (!ok) return false;` handled it. Read as hiding it, a correct contract was robbed."""
    handled = STORED_PAYEE.replace("""    function release() external {""",
                                   """    function release() external returns (bool) {""")
    handled = handled.replace("""        ok;
        released += 1 ether;
""", """        if (!ok) return false;
        released += 1 ether;
        return true;
""")
    r = _adversarial(tmp_path, "Fund", handled, handled)
    assert r.counterexample == {"adversarial_divergence": False, "adversarial_blind": True}


def test_the_overflow_rule_guards_a_product_inside_a_check():
    from solsmith.agents.patcher import DeterministicPatcher as D

    src = ("pragma solidity ^0.4.24;\ncontract C {\n    uint constant PRICE = 1 ether;\n"
           "    function buy(uint n) public payable {\n"
           "        require(msg.value == n * PRICE);\n    }\n}\n")
    out = D._guard_overflow(src, "buy", "C")
    assert "require(n == 0 || (n * PRICE) / n == PRICE);" in out
    assert out.index("(n * PRICE) / n") < out.index("msg.value == n * PRICE")


def test_the_overflow_rule_leaves_an_index_alone():
    """`gaps[gaps.length - 1]` became `require(gaps[gaps.length >= 1]);`, which is not valid."""
    from solsmith.agents.patcher import DeterministicPatcher as D

    src = ("pragma solidity ^0.4.24;\ncontract C {\n    uint[] gaps;\n"
           "    function f() public returns (uint id) {\n"
           "        id = gaps[gaps.length-1];\n    }\n}\n")
    assert D._guard_overflow(src, "f", "C") == src

