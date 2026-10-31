"""The actors behind the new patterns, run under real forge against small contracts.

Each must fire on the bug and stay silent on the repair -- the existential obligation
rests on exactly that, and both actors judge by behaviour (a payout, a frozen call) that
only running the Solidity shows.

* Stale blockhash: a guess of zero, locked in and left to age past 256 blocks, wins
  against `blockhash(stored)`; with the window check it cannot be settled.
* Blocking payee: a payee that refuses payment freezes an auction that pushes the refund;
  with the refund credited to a ledger the honest outbid goes through. And a contract
  that freezes nobody (it pays the caller) must not read as frozen.
"""
from __future__ import annotations

import subprocess

import pytest

from solsmith.scaffold import make_project
from solsmith.verify import harness_gen as hg

TARGETS = """// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.20;

contract Predict {
    struct G { uint256 block; bytes32 guess; }
    mapping(address => G) guesses;
    constructor() payable {}
    function lockInGuess(bytes32 h) public payable {
        require(msg.value == 1 ether);
        guesses[msg.sender] = G(block.number + 1, h);
    }
    function settle() public {
        require(block.number > guesses[msg.sender].block);
        bytes32 answer = blockhash(guesses[msg.sender].block);
        guesses[msg.sender].block = 0;
        if (guesses[msg.sender].guess == answer) payable(msg.sender).transfer(2 ether);
    }
}

contract PredictWindowed {
    struct G { uint256 block; bytes32 guess; }
    mapping(address => G) guesses;
    constructor() payable {}
    function lockInGuess(bytes32 h) public payable {
        require(msg.value == 1 ether);
        guesses[msg.sender] = G(block.number + 1, h);
    }
    function settle() public {
        require(block.number > guesses[msg.sender].block);
        uint256 n = guesses[msg.sender].block;
        require(n < block.number && block.number - n <= 256);
        bytes32 answer = blockhash(n);
        guesses[msg.sender].block = 0;
        if (guesses[msg.sender].guess == answer) payable(msg.sender).transfer(2 ether);
    }
}

contract PushAuction {
    address front;
    uint256 bidAmount;
    function bid() public payable {
        require(msg.value > bidAmount);
        if (front != address(0)) {
            require(payable(front).send(bidAmount));
        }
        front = msg.sender;
        bidAmount = msg.value;
    }
}

contract PullAuction {
    address front;
    uint256 bidAmount;
    mapping(address => uint256) owed;
    function bid() public payable {
        require(msg.value > bidAmount);
        if (front != address(0)) {
            owed[front] += bidAmount;
        }
        front = msg.sender;
        bidAmount = msg.value;
    }
    function withdrawOwed() public {
        uint256 a = owed[msg.sender];
        owed[msg.sender] = 0;
        payable(msg.sender).transfer(a);
    }
}

/// Pays only the caller: a refusing caller blocks nobody but itself.
contract SelfPay {
    function bid() public payable { payable(msg.sender).transfer(msg.value); }
}
"""

TEST = """// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.20;

import "forge-std/Test.sol";
import "../src/Targets.sol";
import "./Actor.sol";

contract ActorTest is Test {
    function _stale(address t) internal returns (bool) {
        vm.deal(t, 10 ether);
        vm.roll(1000);
        Attacker0 a = new Attacker0();
        vm.deal(address(a), 10 ether);
        return a.attack(t, new uint256[](0));
    }

    function testStaleBlockhashWinsWithoutTheWindow() public {
        assertTrue(_stale(address(new Predict{value: 5 ether}())));
    }

    function testStaleBlockhashLosesWithTheWindow() public {
        assertFalse(_stale(address(new PredictWindowed{value: 5 ether}())));
    }

    function _block(address t) internal returns (bool) {
        Attacker1 a = new Attacker1();
        vm.deal(address(a), 100 ether);
        return a.attack(t, new uint256[](0));
    }

    function testARefusingPayeeFreezesAPushAuction() public {
        assertTrue(_block(address(new PushAuction())));
    }

    function testARefusingPayeeDoesNotFreezeAPullAuction() public {
        assertFalse(_block(address(new PullAuction())));
    }

    function testPayingTheCallerFreezesNobody() public {
        assertFalse(_block(address(new SelfPay())));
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
    work = make_project(tmp_path_factory.mktemp("actors") / "p", TARGETS, "Targets.sol")
    stale = hg._rendered_actor(hg.STALE_BLOCKHASH_ATTACKER, 0,
                               lock_sig="lockInGuess(bytes32)", drain_sig="settle()")
    blocking = hg._rendered_actor(hg.BLOCKING_PAYEE_ATTACKER, 1,
                                  fund_sig="bid()", drain_sig="bid()")
    (work / "test" / "Actor.sol").write_text(hg.join_actors([stale, blocking]))
    (work / "test" / "ActorTest.t.sol").write_text(TEST)
    p = subprocess.run(["forge", "test", "--match-contract", "ActorTest", "-vv"],
                       cwd=work, capture_output=True, text=True, timeout=600, check=False)
    return p.stdout + p.stderr


@pytest.mark.parametrize("name", ["testStaleBlockhashWinsWithoutTheWindow",
                                  "testStaleBlockhashLosesWithTheWindow",
                                  "testARefusingPayeeFreezesAPushAuction",
                                  "testARefusingPayeeDoesNotFreezeAPullAuction",
                                  "testPayingTheCallerFreezesNobody"])
def test_actor(results, name):
    assert f"[PASS] {name}()" in results, results[-3000:]
