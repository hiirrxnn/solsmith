"""The storage sweep compares the helpers two contracts created as the same helper.

`PrivateDeposit` deploys its `Log` in the constructor and stores the address. The
original's `Log` and the patch's are at different addresses because their deployers are,
so the raw-word comparison reported a storage divergence on every input and a correct
overflow guard on `CashOut` was refuted as changing honest behaviour. These run the
generated helper under forge: corresponding children compare equal, and a slot pointing
anywhere else still diverges.
"""
from __future__ import annotations

import subprocess

import pytest

from solsmith.scaffold import make_project
from solsmith.verify import harness_gen as hg

PARENT = """// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.20;

contract Child { uint256 public n; }

contract Parent {
    uint256 public x = 7;
    Child public log;
    constructor() { log = new Child(); }
}
"""

TEST = """// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.20;

import "forge-std/Test.sol";
import "../src/Parent.sol";

contract StorageTest is Test {
    Parent a;
    Parent b;

    function setUp() public {
        a = new Parent();
        b = new Parent();
    }

    function testCorrespondingChildrenCompareEqual() public view {
        _assertStorageEq();
    }

    function testAChildPointingElsewhereDiverges() public {
        vm.store(address(b), bytes32(uint256(1)), bytes32(uint256(uint160(address(0xBEEF)))));
        _assertStorageEq();
    }

    function testTheOtherContractsChildDiverges() public {
        // b pointing at a's helper is not b's own helper.
        vm.store(address(b), bytes32(uint256(1)), vm.load(address(a), bytes32(uint256(1))));
        vm.store(address(a), bytes32(uint256(1)), bytes32(uint256(uint160(address(0xBEEF)))));
        _assertStorageEq();
    }
__HELPER__}
"""


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    from solsmith.doctor import require_toolchain

    try:
        require_toolchain()
    except RuntimeError as exc:
        pytest.skip(str(exc))
    work = make_project(tmp_path_factory.mktemp("storage") / "p", PARENT, "Parent.sol")
    helper = hg._STORAGE_HELPER.format(n_slots=4)
    (work / "test" / "Storage.t.sol").write_text(TEST.replace("__HELPER__", helper))
    p = subprocess.run(["forge", "test", "--match-contract", "StorageTest", "-vv"],
                       cwd=work, capture_output=True, text=True, timeout=600, check=False)
    return p.stdout + p.stderr


def test_corresponding_children_compare_equal(results):
    assert "[PASS] testCorrespondingChildrenCompareEqual()" in results, results[-3000:]


@pytest.mark.parametrize("name", ["testAChildPointingElsewhereDiverges",
                                  "testTheOtherContractsChildDiverges"])
def test_anything_else_still_diverges(results, name):
    assert "storage divergence" in _line(results, name), results[-3000:]


def _line(out: str, name: str) -> str:
    return next((ln for ln in out.splitlines() if f"{name}()" in ln and "FAIL" in ln), "")
