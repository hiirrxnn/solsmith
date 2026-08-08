// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "forge-std/Test.sol";
import {Vault} from "../src/Vault.sol";

/// The author's test suite. SolSmith's inner loop requires these to keep passing, and
/// `forge snapshot` reads its per-test gas numbers from exactly these functions -- which
/// is why the eval-set constraint in docs/BUILD_ORDER.md is "no tests, no result".
contract VaultTest is Test {
    Vault internal vault;

    address internal alice = address(0xA11CE);
    address internal bob = address(0xB0B);

    function setUp() public {
        vault = new Vault();
        vm.deal(alice, 100 ether);
        vm.deal(bob, 100 ether);
    }

    function test_deposit_credits_balance() public {
        vm.prank(alice);
        vault.deposit{value: 1 ether}();
        assertEq(vault.totalDeposits(), 1 ether);
    }

    function test_deposit_accumulates_across_senders() public {
        vm.prank(alice);
        vault.deposit{value: 1 ether}();
        vm.prank(bob);
        vault.deposit{value: 2 ether}();
        assertEq(vault.totalDeposits(), 3 ether);
    }

    function test_withdraw_returns_funds() public {
        vm.prank(alice);
        vault.deposit{value: 5 ether}();

        uint256 before = alice.balance;
        vm.prank(alice);
        vault.withdraw();

        assertEq(alice.balance, before + 5 ether);
        assertEq(vault.totalDeposits(), 0);
    }

    function test_withdraw_without_balance_reverts() public {
        vm.prank(alice);
        vm.expectRevert("no balance");
        vault.withdraw();
    }

    function test_ratio_is_zero_on_empty_vault() public view {
        assertEq(vault.ratio(1000), 0);
    }

    function test_ratio_matches_formula() public {
        vm.prank(alice);
        vault.deposit{value: 4 ether}();
        uint256 t = vault.totalDeposits();
        assertEq(vault.ratio(1000), (1000 * t) / (t + 1));
    }

    /// The property the storage-caching optimization must preserve: `ratio` is a pure
    /// function of (x, totalDeposits), so caching the SLOAD cannot change it.
    function testFuzz_ratio_depends_only_on_x_and_total(uint96 deposit, uint96 x) public {
        // Bounded to what alice actually holds: an unbounded uint96 is up to 7.9e28 wei
        // and the deposit would revert for lack of funds, not for anything we are testing.
        uint256 amount = bound(uint256(deposit), 1, 100 ether);
        vm.prank(alice);
        vault.deposit{value: amount}();

        uint256 t = vault.totalDeposits();
        assertEq(vault.ratio(x), (uint256(x) * t) / (t + 1));
    }

    function test_factory_is_deployer() public view {
        assertEq(vault.factory(), address(this));
    }

    receive() external payable {}
}
