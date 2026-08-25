// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

/// A contract with no project and no tests -- the `solsmith optimise` entry case.
contract Treasury {
    mapping(address => uint256) public credits;
    uint256 public totalCredits;
    address public admin;

    constructor() {
        admin = msg.sender;
    }

    function deposit() external payable {
        credits[msg.sender] += msg.value;
        totalCredits += msg.value;
    }

    function payout() external {
        uint256 owed = credits[msg.sender];
        require(owed > 0, "nothing owed");
        (bool ok, ) = msg.sender.call{value: owed}("");
        require(ok, "payout failed");
        credits[msg.sender] = 0;
        totalCredits -= owed;
    }

    function utilisation(uint256 scale) external view returns (uint256) {
        if (totalCredits == 0) {
            return 0;
        }
        return (scale * totalCredits) / (totalCredits + 1);
    }
}
