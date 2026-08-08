// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

/// SolSmith fixture: access control, parallel bool mappings, packable struct,
/// timestamp dependence, unchecked low-level call.
/// Expected Slither findings: unchecked-lowlevel (sweep), timestamp (isExpired),
/// arbitrary-send-eth or suicidal family (sweep).
contract Roles {
    // Three parallel address=>bool registries -> bitmap packing candidate.
    mapping(address => bool) public isAdmin;
    mapping(address => bool) public isMinter;
    mapping(address => bool) public isPauser;

    address public factory;          // constructor only -> immutable candidate
    address public admin;            // reassignable

    // 128 + 64 + 64 = 256 bits -> single slot when reordered.
    struct Position {
        uint128 amount;
        uint64 start;
        uint64 end;
    }
    mapping(address => Position) public positions;

    constructor() {
        factory = msg.sender;
        admin = msg.sender;
    }

    /// Unguarded initializer: callable by anyone, any number of times.
    function initialize(address newAdmin) external {
        admin = newAdmin;
    }

    /// State-mutating, external, no authorisation check.
    function setMinter(address a, bool v) external {
        isMinter[a] = v;
    }

    /// Correctly gated -> access_controlled holds for this one.
    function setPauser(address a, bool v) external {
        require(msg.sender == admin, "not admin");
        isPauser[a] = v;
    }

    /// Branch decided by a miner-influenced value.
    function isExpired(address a) external view returns (bool) {
        return block.timestamp > positions[a].end;
    }

    /// Low-level call whose return value is discarded.
    function sweep(address to) external {
        to.call{value: address(this).balance}("");
    }
}
