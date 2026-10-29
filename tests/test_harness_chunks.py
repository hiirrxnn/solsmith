"""A harness too large to deploy is split by entrypoint, and nothing else changes.

`SmartBillions`' harness rendered to 174 KB of runtime and `PandaCore`'s to 209 KB, past
what the 30M gas limit deploys, so forge failed the constructor and none of their 34
rounds ran a test (recorded inconclusive since 7482518). Each chunk is the same contract
with a share of the entrypoints' benign and lock-out tests.
"""
from __future__ import annotations

import re

from solsmith.verify import harness_gen as hg
from solsmith.verify.equivalence import EquivalenceMode
from solsmith.verify.harness_gen import CHUNK_ENTRYPOINTS, Entrypoint

C, S = EquivalenceMode.CONDITIONAL, EquivalenceMode.STRICT


def _eps(n: int) -> list[Entrypoint]:
    out = [Entrypoint(name=f"f{i}", sig=f"f{i}(uint256)", params=[("uint256", "x")])
           for i in range(n)]
    out += [Entrypoint(name="pay", sig="pay()", is_payable=True),
            Entrypoint(name="pay", sig="pay(uint256)", params=[("uint256", "x")],
                       is_payable=True)]                       # an overload: `pay_1`
    return out


def _render(eps, mode):
    return hg.generate(name="SolSmithWDiff", mode=mode, orig="W", patched="W",
                       orig_path="./orig/W.sol", patched_path="./patched/W.sol",
                       functions=eps, findings=[], fallback_target="f0",
                       pattern_ids=["vuln.explicit_overflow_check"])


def _contracts(src: str) -> list[str]:
    return re.findall(r"^contract (\w+) is Test", src, re.M)


def test_a_harness_under_the_limit_is_rendered_as_before(monkeypatch):
    eps = _eps(CHUNK_ENTRYPOINTS - 2)
    for mode in (S, C):
        src = _render(eps, mode)
        assert _contracts(src)[0] == "SolSmithWDiff"
        assert "SolSmithWDiff1" not in src
        monkeypatch.setattr(hg, "chunked",
                            lambda template, fields, *a: template.format(**fields))
        assert _render(eps, mode) == src
        monkeypatch.undo()


def test_every_entrypoint_is_tested_once_across_the_chunks():
    eps = _eps(40)
    for mode in (S, C):
        src = _render(eps, mode)
        diff = [c for c in _contracts(src) if not c.endswith("Check")]
        assert diff == ["SolSmithWDiff", "SolSmithWDiff1", "SolSmithWDiff2"]
        for e in eps:
            assert src.count(f"function testDiff_{e.name}(") == (2 if e.name == "pay"
                                                                  else 1)
        assert src.count("function setUp()") == len(diff) + (mode is S)    # + the twins
        assert src.count('pragma solidity') == 1


def test_the_adversarial_tests_stay_in_the_first_chunk():
    src = _render(_eps(40), C)
    first, rest = src.split("contract SolSmithWDiff1 is Test", 1)
    assert "function testAdv_" in first and "function testAdv_" not in rest


def test_lockout_names_and_stake_are_the_unsplit_ones():
    eps = _eps(40)
    whole = hg.render_lockout_tests(eps)
    parts = "".join(hg.render_lockout_tests(eps[i:i + 14], seeded=eps)
                    for i in range(0, len(eps), 14))
    names = re.compile(r"function (testDiffLockout_\w+)\(")
    assert sorted(names.findall(parts)) == sorted(names.findall(whole))
    assert "testDiffLockout_pay_1" in parts
    stake = re.compile(r"(\d+) ether\b")
    assert set(stake.findall(parts)) == set(stake.findall(whole))


WIDE = ("// SPDX-License-Identifier: UNLICENSED\npragma solidity ^0.8.20;\n"
        "contract Wide {\n    mapping(uint256 => uint256) public v;\n"
        + "".join(f"    function f{i}(uint256 x) external {{ v[{i}] = x; }}\n"
                  for i in range(40))
        + "    function pay() external payable { v[999] += msg.value; }\n}\n")


def test_a_chunked_harness_compiles_and_every_test_runs(tmp_path, monkeypatch):
    import json
    import shutil
    import subprocess

    import pytest

    if shutil.which("forge") is None:
        pytest.skip("forge not installed")
    from slither import Slither

    from solsmith.scaffold import make_project
    from solsmith.verify.equivalence import (ComparisonPolicy, EquivalenceVerifier,
                                             Outcome)

    seen: list[str] = []
    run = subprocess.run

    def keep(cmd, *a, **k):
        p = run(cmd, *a, **k)
        if isinstance(cmd, list) and cmd[1:2] == ["test"] and "--json" in cmd:
            seen.extend(n for suite in json.loads(p.stdout).values()
                        for n in suite["test_results"])
        return p

    monkeypatch.setattr(subprocess, "run", keep)
    for mode in (S, C):
        seen.clear()
        root = make_project(tmp_path / mode.name, WIDE, "Wide.sol")
        try:
            wide = next(c for c in Slither(str(root / "src" / "Wide.sol")).contracts
                        if c.name == "Wide")
        except Exception as exc:                                 # noqa: BLE001
            pytest.skip(f"slither could not compile the fixture: {exc}")
        harness = hg.synthesise(root / "test" / "solsmith", "Wide", mode, WIDE, WIDE,
                                wide, [], drain_hint="f0",
                                pattern_ids=["vuln.explicit_overflow_check"])
        assert "contract SolSmithWideDiff2 is Test" in harness.read_text()
        r = EquivalenceVerifier(root, fuzz_runs=32)._fuzz(
            harness.relative_to(root), mode, ComparisonPolicy())
        assert r.outcome is Outcome.HOLDS, (mode, r.detail)
        n_eps = len(hg.entrypoints(wide))
        assert n_eps > 2 * CHUNK_ENTRYPOINTS
        assert sum(n.startswith("testDiff_") for n in seen) == n_eps
        if mode is C:
            assert sum(n.startswith("testDiffLockout_") for n in seen) == n_eps
            assert sum(n.startswith("testAdv_") for n in seen) >= 1
