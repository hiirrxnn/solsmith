// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

/// SolSmith fixture: the antagonistic pair, on one function.
///
/// `claim()` is simultaneously a storage-caching candidate and a CEI violation, and the
/// two rewrites genuinely interfere:
///
///   gas.storage_to_memory_cache  wants to hoist the repeated `totalStaked` reads into
///                                a local, because it is read three times.
///   vuln.cei_reorder             wants to move the state writes ahead of the external
///                                call, so re-entry cannot observe stale accounting.
///
/// The third read of `totalStaked` happens *after* the external call and *after* the
/// decrement, so a hoisted local reports the pre-decrement value. Applying both rewrites
/// leaves the emitted event permanently wrong. `patterns/` records this as
/// CONFLICTS_WITH; a pipeline without that edge applies both and ships the bug.
contract Staking {
    mapping(address => uint256) public stakes;
    uint256 public totalStaked;
    uint256 public rewardPool;

    event Claimed(address indexed who, uint256 reward, uint256 remainingStake);

    constructor() payable {
        rewardPool = msg.value;
    }

    function stake() external payable {
        stakes[msg.sender] += msg.value;
        totalStaked += msg.value;
    }

    /// Reads totalStaked three times; writes state after the external call.
    function claim() external {
        uint256 amount = stakes[msg.sender];
        require(amount > 0, "nothing staked");
        require(totalStaked > 0, "empty pool");

        uint256 reward = (amount * rewardPool) / totalStaked;

        (bool ok, ) = msg.sender.call{value: amount + reward}("");
        require(ok, "transfer failed");

        stakes[msg.sender] = 0;
        totalStaked -= amount;
        rewardPool -= reward;

        // Third read -- after the call and after the decrement. Hoisting the reads into
        // a local silently changes this to the pre-decrement value.
        emit Claimed(msg.sender, reward, totalStaked);
    }

    function shareOf(address who) external view returns (uint256) {
        if (totalStaked == 0) {
            return 0;
        }
        return (stakes[who] * 1e18) / totalStaked;
    }

    receive() external payable {
        rewardPool += msg.value;
    }
}
