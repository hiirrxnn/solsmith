// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

/// SolSmith fixture: loop patterns and calldata eligibility.
/// Expected Slither findings: cache-array-length (total).
contract Loops {
    uint256[] public items;

    /// Re-reads items.length every iteration, counter bounded by that length.
    /// Candidates: cached_array_length, unchecked_increment.
    function total() external view returns (uint256 s) {
        for (uint256 i = 0; i < items.length; i++) {
            s += items[i];
        }
    }

    /// Read-only memory array parameter on an external function -> calldata candidate.
    function sumMemory(uint256[] memory xs) external pure returns (uint256 s) {
        for (uint256 i = 0; i < xs.length; ++i) {
            s += xs[i];
        }
    }

    /// Already calldata -> the optimization must NOT be offered again.
    function sumCalldata(uint256[] calldata xs) external pure returns (uint256 s) {
        for (uint256 i = 0; i < xs.length; ++i) {
            s += xs[i];
        }
    }

    /// Mutates its parameter -> calldata is NOT applicable.
    function normalise(uint256[] memory xs) external pure returns (uint256[] memory) {
        for (uint256 i = 0; i < xs.length; ++i) {
            xs[i] = xs[i] * 2;
        }
        return xs;
    }
}
