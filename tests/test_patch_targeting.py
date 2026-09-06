"""The deterministic patcher must edit the function the plan named, in the contract it named.

`_body` located a function by searching the whole file. SmartBugs files routinely bundle
several contracts -- a token interface beside its implementation, a victim beside its
attacker -- and 10 of the 143 declare the same function name in more than one of them. So
the rule edited whichever came first.

Both failure modes are silent in different ways, and neither reads as a targeting bug:

* the wrong contract is repaired, the target is left alone, and the verifier correctly
  reports the exploit still open -- a *vacuous repair*, which is a claim about patch
  quality;
* or `inner` is a whole contract body rather than a function body, and a rule that
  inserts at the top of it emits a statement at contract scope -- reported as "patched
  contract does not compile", which is a claim about the rewrite.

Every test below therefore asserts *where* an edit landed, not that an edit happened.
A test that checked only "the source changed" passes against both bugs.
"""
import sys
from pathlib import Path
from typing import ClassVar

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.agents.patcher import DeterministicPatcher as D

# An abstract declaration followed by its implementation: the shape of every ERC20 file
# in the corpus. The declaration has no body, so a locator that scans for the next `{`
# runs past the `;` and lands on the *next contract's* opening brace.
ABSTRACT_THEN_IMPL = """pragma solidity ^0.4.24;
contract Owned {
  address public owner;
  function changeOwner(address n) public;
}
contract Wallet is Owned {
  function changeOwner(address n) public {
    owner = n;
  }
}
"""

# An attacker and a victim in one file, both with `withdraw`. `reentrancy/
# modifier_reentrancy.sol` and `unchecked_low_level_calls/0xb0510d...` are this shape.
ATTACKER_THEN_VICTIM = """pragma solidity ^0.4.24;
contract Attacker {
  address public owner;
  function withdraw(uint a) public {
    msg.sender.send(a);
  }
}
contract Victim {
  address public owner;
  mapping(address=>uint) bal;
  function withdraw(uint a) public {
    bal[msg.sender] -= a;
    msg.sender.send(a);
  }
}
"""


def _contract_body(source: str, name: str) -> str:
    lo, hi = D._contract_span(source, name)
    return source[lo:hi]


# ------------------------------------------------------------------ locating

def test_a_bodiless_declaration_is_not_mistaken_for_the_implementation():
    """`inner` must be one function, not everything up to the next closing brace."""
    body = D._body(ABSTRACT_THEN_IMPL, "changeOwner", "Wallet")
    assert body is not None
    assert body.inner.strip() == "owner = n;"


def test_the_search_is_confined_to_the_named_contract():
    body = D._body(ATTACKER_THEN_VICTIM, "withdraw", "Victim")
    assert body is not None
    assert "bal[msg.sender] -= a;" in body.inner


def test_naming_the_other_contract_finds_the_other_function():
    """Proof the scoping is real and not just picking the last match."""
    body = D._body(ATTACKER_THEN_VICTIM, "withdraw", "Attacker")
    assert body is not None
    assert "bal[msg.sender]" not in body.inner


def test_an_unknown_contract_name_falls_back_to_the_file():
    """Callers without a contract name -- and there are still some -- must keep working."""
    assert D._body(ATTACKER_THEN_VICTIM, "withdraw", "NoSuchContract") is not None
    assert D._body(ATTACKER_THEN_VICTIM, "withdraw") is not None


# ------------------------------------------------------------------ rules

def test_the_owner_guard_lands_inside_the_function():
    """It used to land at contract scope, which is not valid Solidity."""
    out = D._guard_owner(ABSTRACT_THEN_IMPL, "changeOwner", "Wallet")
    guarded = _contract_body(out, "Wallet")
    before_fn = guarded.split("function changeOwner")[0]
    assert "require(msg.sender == owner);" not in before_fn, (
        "the guard was inserted at contract scope:\n" + out)
    assert "require(msg.sender == owner);" in guarded


def test_the_return_value_check_repairs_the_named_contract():
    out = D._check_return_value(ATTACKER_THEN_VICTIM, "withdraw", "Victim")
    assert "require(msg.sender.send(a));" in _contract_body(out, "Victim")
    assert "require(" not in _contract_body(out, "Attacker")


def test_the_return_value_check_leaves_the_other_contract_alone():
    """The half that used to be inverted: the attacker got the fix, the victim did not."""
    out = D._check_return_value(ATTACKER_THEN_VICTIM, "withdraw", "Attacker")
    assert "require(msg.sender.send(a));" in _contract_body(out, "Attacker")
    assert "require(" not in _contract_body(out, "Victim")


def test_an_identical_function_in_another_contract_is_not_also_edited():
    """Splicing by text rewrote every occurrence; splicing by position rewrites one.

    Two contracts in one file with a byte-identical function is exactly what an
    interface and a thin wrapper look like, and the corpus is full of them.
    """
    twins = """pragma solidity ^0.4.24;
contract A {
  function pay(address t, uint v) public {
    t.send(v);
  }
}
contract B {
  function pay(address t, uint v) public {
    t.send(v);
  }
}
"""
    out = D._check_return_value(twins, "pay", "B")
    assert out.count("require(t.send(v));") == 1, out
    assert "require(" not in _contract_body(out, "A")


def test_apply_passes_the_contract_through():
    """The rules are only as well-targeted as the caller that invokes them."""
    class _Plan:
        pattern_ids: ClassVar[list[str]] = ["vuln.check_return_value"]

    class _Facts:
        signature = "Victim.withdraw(uint256)"
        holds_properties: ClassVar[set[str]] = set()

    res = D().apply(_Plan(), _Facts(), ATTACKER_THEN_VICTIM, "Victim", set())
    assert res.applied == ["vuln.check_return_value"]
    assert "require(msg.sender.send(a));" in _contract_body(res.source, "Victim")
    assert "require(" not in _contract_body(res.source, "Attacker")
