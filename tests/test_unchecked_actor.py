"""The unchecked-call actor must see a payment *attempted* before it calls one ignored.

The actor refuses every payment and counts an exploit when the target reports success
while nothing arrived. A call that pays no one satisfies that too: `TokenBank.Deposit()`
pays nothing, and `WithdrawToken` behind an `if (owner == msg.sender) _;` modifier
silently skips its body for anyone else. Both "reported success and delivered nothing"
on the original *and* on a correct patch, so the round was filed as a vacuous repair --
a refutation of a repair that closed the bug.

These run the rendered actor against three small contracts under real forge, because
the defect was in what the Solidity does, not in its shape.
"""
from __future__ import annotations

import subprocess

import pytest

from solsmith.scaffold import make_project
from solsmith.verify import harness_gen as hg

TARGETS = """// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.20;

/// Pays the caller and ignores whether the payment landed: the bug.
contract Unchecked {
    mapping(address => uint256) public bal;
    function deposit() public payable { bal[msg.sender] += msg.value; }
    function withdraw() public {
        uint256 b = bal[msg.sender];
        bal[msg.sender] = 0;
        payable(msg.sender).send(b);
    }
}

/// The repair: the same payment, checked.
contract Checked {
    mapping(address => uint256) public bal;
    function deposit() public payable { bal[msg.sender] += msg.value; }
    function withdraw() public {
        uint256 b = bal[msg.sender];
        bal[msg.sender] = 0;
        require(payable(msg.sender).send(b));
    }
}

/// Pays no one. Reports success and delivers nothing, and is not an unchecked send.
contract Inert {
    mapping(address => uint256) public bal;
    function deposit() public payable { bal[msg.sender] += msg.value; }
    function withdraw() public {}
}

/// TokenBank's shape: an owner-only token transfer behind a modifier that skips rather
/// than reverts, its result ignored. Only the owner reaches the call, and no ether moves.
contract TokenDesk {
    address public owner = address(0xB0B);
    modifier onlyOwner { if (msg.sender == owner) _; }
    function withdrawToken(address token, uint256 amount, address to) public onlyOwner {
        token.call(abi.encodeWithSignature("transfer(address,uint256)", to, amount));
    }
}

/// `Caller.callAddress`: a bare call to a caller-chosen address, no value and no data,
/// its result ignored. The only evidence of the attempt is that the callee was called.
contract BareCaller {
    function deposit() public payable {}
    function callAddress(address a) public {
        a.call("");
    }
}

contract CheckedBareCaller {
    function deposit() public payable {}
    function callAddress(address a) public {
        (bool ok, ) = a.call("");
        require(ok);
    }
}

contract CheckedTokenDesk {
    address public owner = address(0xB0B);
    modifier onlyOwner { if (msg.sender == owner) _; }
    function withdrawToken(address token, uint256 amount, address to) public onlyOwner {
        (bool ok, ) = token.call(abi.encodeWithSignature("transfer(address,uint256)", to, amount));
        require(ok);
    }
}
"""

TEST = """// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.20;

import "forge-std/Test.sol";
import "../src/Targets.sol";
import "./Actor.sol";

contract ActorTest is Test {
    function _attack(address t) internal returns (bool) {
        Attacker0 a = new Attacker0();
        vm.deal(address(a), 10 ether);
        return a.attack(t, new uint256[](0));
    }

    function testFiresOnAnIgnoredPayment() public {
        assertTrue(_attack(address(new Unchecked())));
    }

    function testDoesNotFireOnACheckedPayment() public {
        assertFalse(_attack(address(new Checked())));
    }

    function testDoesNotFireWhereNothingIsPaid() public {
        assertFalse(_attack(address(new Inert())));
    }

    /// The storage words every actor is handed; the owner lives in one.
    function _desk(address t) internal returns (bool) {
        Attacker1 a = new Attacker1();
        uint256[] memory hint = new uint256[](1);
        hint[0] = uint256(uint160(address(0xB0B)));
        return a.attack(t, hint);
    }

    function testFiresOnAnIgnoredTokenCallReachedAsTheOwner() public {
        assertTrue(_desk(address(new TokenDesk())));
    }

    function testDoesNotFireOnACheckedTokenCall() public {
        assertFalse(_desk(address(new CheckedTokenDesk())));
    }

    function _bare(address t) internal returns (bool) {
        Attacker2 a = new Attacker2();
        vm.deal(address(a), 10 ether);
        return a.attack(t, new uint256[](0));
    }

    function testFiresOnAnIgnoredBareCall() public {
        assertTrue(_bare(address(new BareCaller())));
    }

    function testDoesNotFireOnACheckedBareCall() public {
        assertFalse(_bare(address(new CheckedBareCaller())));
    }
}
"""


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    from solsmith.doctor import require_toolchain

    try:
        require_toolchain()
    except RuntimeError as exc:
        pytest.skip(str(exc))
    work = make_project(tmp_path_factory.mktemp("actor") / "p", TARGETS, "Targets.sol")
    payer = hg._rendered_actor(hg.UNCHECKED_CALL_ATTACKER, 0,
                               fund_sig="deposit()", drain_sig="withdraw()")
    desk = hg._rendered_actor(
        hg.UNCHECKED_CALL_ATTACKER, 1, fund_sig="deposit()",
        drain_call='abi.encodeWithSignature("withdrawToken(address,uint256,address)", '
                   'address(this), 1 ether, address(this))')
    bare = hg._rendered_actor(
        hg.UNCHECKED_CALL_ATTACKER, 2, fund_sig="deposit()",
        drain_call='abi.encodeWithSignature("callAddress(address)", address(this))')
    (work / "test" / "Actor.sol").write_text(hg.join_actors([payer, desk, bare]))
    (work / "test" / "ActorTest.t.sol").write_text(TEST)
    p = subprocess.run(["forge", "test", "--match-contract", "ActorTest", "-vv"],
                       cwd=work, capture_output=True, text=True, timeout=600, check=False)
    return p.stdout + p.stderr


@pytest.mark.parametrize("name", ["testFiresOnAnIgnoredPayment",
                                  "testDoesNotFireOnACheckedPayment",
                                  "testDoesNotFireWhereNothingIsPaid",
                                  "testFiresOnAnIgnoredTokenCallReachedAsTheOwner",
                                  "testDoesNotFireOnACheckedTokenCall",
                                  "testFiresOnAnIgnoredBareCall",
                                  "testDoesNotFireOnACheckedBareCall"])
def test_actor(results, name):
    assert f"[PASS] {name}()" in results, results[-3000:]
