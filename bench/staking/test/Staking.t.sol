// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "forge-std/Test.sol";
import {Staking} from "../src/Staking.sol";

contract StakingTest is Test {
    Staking internal pool;

    address internal alice = address(0xA11CE);
    address internal bob = address(0xB0B);

    event Claimed(address indexed who, uint256 reward, uint256 remainingStake);

    function setUp() public {
        pool = new Staking{value: 10 ether}();
        vm.deal(alice, 100 ether);
        vm.deal(bob, 100 ether);
    }

    function _stake(address who, uint256 amount) internal {
        vm.prank(who);
        pool.stake{value: amount}();
    }

    function test_stake_credits_totals() public {
        _stake(alice, 1 ether);
        assertEq(pool.totalStaked(), 1 ether);
        assertEq(pool.stakes(alice), 1 ether);
    }

    function test_claim_pays_stake_plus_reward() public {
        _stake(alice, 2 ether);
        _stake(bob, 6 ether);

        uint256 before = alice.balance;
        vm.prank(alice);
        pool.claim();

        // alice holds 2/8 of the pool, so 2.5 ether of the 10 ether reward pool
        assertEq(alice.balance, before + 2 ether + 2.5 ether);
        assertEq(pool.stakes(alice), 0);
        assertEq(pool.totalStaked(), 6 ether);
    }

    /// The test that pins the interaction. `remainingStake` is read AFTER the decrement,
    /// so it must be the post-decrement total. Hoisting the `totalStaked` reads into a
    /// local makes this report the pre-decrement value instead -- which is exactly what
    /// happens if a gas pass caches the reads and a security pass then reorders the
    /// writes ahead of the external call.
    function test_claimed_event_reports_post_decrement_total() public {
        _stake(alice, 2 ether);
        _stake(bob, 6 ether);

        vm.expectEmit(true, false, false, true);
        emit Claimed(alice, 2.5 ether, 6 ether);   // 8 - 2 = 6, NOT 8

        vm.prank(alice);
        pool.claim();
    }

    function test_claim_without_stake_reverts() public {
        vm.prank(alice);
        vm.expectRevert("nothing staked");
        pool.claim();
    }

    function test_shareOf_is_zero_on_empty_pool() public view {
        assertEq(pool.shareOf(alice), 0);
    }

    function test_shareOf_matches_proportion() public {
        _stake(alice, 1 ether);
        _stake(bob, 3 ether);
        assertEq(pool.shareOf(alice), (1 ether * 1e18) / 4 ether);
    }

    function testFuzz_shareOf_tracks_totals(uint96 a, uint96 b) public {
        uint256 sa = bound(uint256(a), 1, 50 ether);
        uint256 sb = bound(uint256(b), 1, 50 ether);
        _stake(alice, sa);
        _stake(bob, sb);
        assertEq(pool.shareOf(alice), (sa * 1e18) / (sa + sb));
    }

    receive() external payable {}
}
