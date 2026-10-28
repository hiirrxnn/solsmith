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
                 capture_output=True, text=True)
    results = {n: r for suite in json.loads(out.stdout).values()
               for n, r in suite["test_results"].items()}
    assert results["testProbe_attackerAsArgument()"]["status"] == "Success", results
