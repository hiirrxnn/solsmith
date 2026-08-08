// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

/// SolSmith fixture: CEI violation, repeated state reads, revert strings, write-once state.
/// Expected Slither findings: reentrancy-eth (withdraw), low-level-calls.
contract Vault {
    mapping(address => uint256) private balances;
    address public factory;          // written only in the constructor -> immutable candidate
    uint256 public totalDeposits;

    constructor() {
        factory = msg.sender;
    }

    function deposit() external payable {
        balances[msg.sender] += msg.value;
        totalDeposits += msg.value;
    }

    /// CEI violation: the state write happens AFTER the external call.
    /// Two revert strings. One low-level call, return value checked.
    function withdraw() external {
        uint256 amount = balances[msg.sender];
        require(amount > 0, "no balance");
        balances[msg.sender] = 0;
        totalDeposits -= amount;
        (bool ok, ) = msg.sender.call{value: amount}("");
        require(ok, "transfer failed");
    }

    /// Reads totalDeposits three times on one path -> storage caching candidate.
    /// No external call, no loop -> eligible for the symbolic equivalence tier.
    function ratio(uint256 x) external view returns (uint256) {
        if (totalDeposits == 0) {
            return 0;
        }
        return (x * totalDeposits) / (totalDeposits + 1);
    }
}
