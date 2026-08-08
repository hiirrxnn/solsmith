// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

/// SolSmith fixture: struct layout. Two structs, one already optimal and one not,
/// so the packability analysis has to distinguish them rather than always saying yes.
contract Packing {
    /// Badly ordered: 128 | 256 | 128 lays out as three slots, but reordering to
    /// (256, 128, 128) fits in two. Packable.
    struct Bad {
        uint128 a;
        uint256 b;
        uint128 c;
    }

    /// 128 + 64 + 64 = 256 exactly, already one slot in declaration order. NOT packable,
    /// and offering the optimization here would be a false positive.
    struct Good {
        uint128 amount;
        uint64 start;
        uint64 end;
    }

    mapping(address => Bad) public bad;
    mapping(address => Good) public good;

    function setBad(uint128 a, uint256 b, uint128 c) external {
        bad[msg.sender] = Bad(a, b, c);
    }

    function readBad() external view returns (uint128, uint256, uint128) {
        Bad memory x = bad[msg.sender];
        return (x.a, x.b, x.c);
    }

    function setGood(uint128 amount, uint64 start, uint64 end) external {
        good[msg.sender] = Good(amount, start, end);
    }
}
