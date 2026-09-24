"""The fuzz arguments the pipeline passes to forge make a campaign reproducible.

Forge 1.7 fuzzes on every core by default and the workers race: under one fixed seed a
probe failed at run 1,056 and then at run 2,238. Only `--threads 1` alongside the seed
made it repeat. This runs forge itself, so a release that changes either behaviour --
the race, or the flag's effect -- fails here instead of silently making the refutation
split irreproducible again.
"""
from __future__ import annotations

import json
import os
import subprocess

import pytest

from solsmith.config import CONFIG
from solsmith.scaffold import CACHE
from solsmith.verify.forge import fuzz_seed_args

PROBE = """// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;
import "forge-std/Test.sol";
contract P is Test {
    // Fails on about one random input in a thousand, and on no dictionary value in
    // particular, so the run at which it first fails is decided by the RNG.
    function testFuzz_rare(uint256 x) public pure {
        require(uint256(keccak256(abi.encode(x))) % 1000 != 7, "hit");
    }
}
"""


def _first_failing_run(root, extra: list[str]) -> int:
    for d in ("cache", "out"):                      # no replay of a persisted failure
        subprocess.run(["rm", "-rf", str(root / d)], check=False)
    out = subprocess.run([CONFIG.tools.forge, "test", "--fuzz-runs", "20000", "--json",
                          *extra], cwd=root, capture_output=True, text=True, check=False)
    result = next(iter(next(iter(json.loads(out.stdout).values()))["test_results"].values()))
    return int(result["kind"]["Fuzz"]["runs"]) if result["kind"]["Fuzz"]["runs"] else -1


@pytest.fixture
def probe(tmp_path, toolchain):
    std = CACHE / "lib" / "forge-std"
    if not (std / "src" / "Test.sol").exists():
        pytest.skip("forge-std not provisioned (run any `solsmith optimise` once)")
    (tmp_path / "test").mkdir()
    (tmp_path / "lib").mkdir()
    os.symlink(std, tmp_path / "lib" / "forge-std")
    (tmp_path / "foundry.toml").write_text(
        '[profile.default]\nsrc = "src"\ntest = "test"\nlibs = ["lib"]\n')
    (tmp_path / "src").mkdir()
    (tmp_path / "test" / "P.t.sol").write_text(PROBE)
    return tmp_path


def test_the_pipelines_fuzz_arguments_reproduce_a_campaign(probe):
    runs = {_first_failing_run(probe, fuzz_seed_args()) for _ in range(3)}
    assert len(runs) == 1, f"same seed, different runs: {sorted(runs)}"


def test_the_seed_still_matters(probe):
    """The control: a determinism that ignored the seed would also pass the test above."""
    other = ["--fuzz-seed", "0x2", "--threads", "1"]
    assert _first_failing_run(probe, fuzz_seed_args()) != _first_failing_run(probe, other)
