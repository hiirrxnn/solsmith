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


# ------------------------------------------------------------------ inheritance

# The counterpart failure to the one scoping fixed. `unchecked_low_level_calls` is full of
# this: a base declares the vulnerable low-level call and the deployable contract inherits
# it. Scoping the search to the named contract alone makes that function invisible, so
# every rule no-ops on precisely the contract `select_target` was fixed to choose.
BASE_DECLARES_THE_BUG = """pragma solidity ^0.4.24;
contract Proxy {
  address public Owner;
  function proxy(address target, bytes data) public payable {
    target.call.value(msg.value)(data);
  }
}
contract VaultProxy is Proxy {
  mapping(address => uint256) public Deposits;
  function deposit() public payable {
    Deposits[msg.sender] += msg.value;
  }
}
"""


def test_a_function_inherited_from_a_base_is_found():
    """`_body(src, "proxy", "VaultProxy")` returned None, so the patcher reported a
    no-op on the contract that actually ships the bug.

    Measured cost of getting this wrong: on the SmartBugs corpus it turned three
    `unchecked_low_level_calls` contracts from verified to `patcher no-op`, and the
    reject reason blamed the rule library for a lookup that never ran.
    """
    body = D._body(BASE_DECLARES_THE_BUG, "proxy", "VaultProxy")
    assert body is not None, "the base was not searched"
    assert "target.call.value(msg.value)(data);" in body.inner


def test_the_repair_lands_in_the_base_that_declares_it():
    """Where the code lives is where the edit belongs -- it is the same file, and the
    derived contract has no copy of the body to patch."""
    out = D._check_return_value(BASE_DECLARES_THE_BUG, "proxy", "VaultProxy")
    assert out != BASE_DECLARES_THE_BUG
    assert "require(target.call.value(msg.value)(data));" in _contract_body(out, "Proxy")


def test_the_derived_contract_is_still_searched_first():
    """An override must win over the base, or scoping has been traded for the opposite
    bug -- repairing the inherited version and leaving the live override alone."""
    overridden = BASE_DECLARES_THE_BUG.replace(
        "  function deposit() public payable {",
        "  function proxy(address target, bytes data) public payable {\n"
        "    require(target != address(0));\n"
        "    target.call.value(msg.value)(data);\n"
        "  }\n"
        "  function deposit() public payable {")
    body = D._body(overridden, "proxy", "VaultProxy")
    assert body is not None
    assert "require(target != address(0));" in body.inner


def test_an_unrelated_contract_is_still_not_searched():
    """The original bug must stay fixed: only bases are followed, not every contract in
    the file. `Attacker` and `Victim` share a name and no inheritance edge."""
    assert D._body(ATTACKER_THEN_VICTIM, "withdraw", "Victim") is not None
    out = D._check_return_value(ATTACKER_THEN_VICTIM, "withdraw", "Victim")
    assert "require(" not in _contract_body(out, "Attacker")


def test_a_base_of_a_base_is_reached():
    """Two levels, which `unchecked_low_level_calls` also contains."""
    deep = BASE_DECLARES_THE_BUG.replace(
        "contract VaultProxy is Proxy {",
        "contract Middle is Proxy { }\ncontract VaultProxy is Middle {")
    body = D._body(deep, "proxy", "VaultProxy")
    assert body is not None
    assert "target.call.value(msg.value)(data);" in body.inner


def test_a_cycle_in_the_inheritance_list_terminates():
    """Malformed source is corpus-normal; the walk must not hang on it."""
    cyclic = """pragma solidity ^0.4.24;
contract A is B { }
contract B is A {
  function pay(address t) public { t.send(1); }
}
"""
    assert D._body(cyclic, "pay", "A") is not None


# ------------------------------------------------------- storage caching on mappings

_DAO = '''pragma solidity ^0.4.19;
contract Bank {
  mapping (address => uint) public balances;
  uint256 public total;
  function collect(uint am) {
    if (balances[msg.sender] >= am && balances[msg.sender] > 0) {
      require(msg.sender.call.value(am)());
      balances[msg.sender] -= am;
    }
  }
  function once(uint am) {
    if (balances[msg.sender] >= am) { balances[msg.sender] -= am; }
  }
  function local() {
    address who = msg.sender;
    if (balances[who] > 0 && balances[who] < 9) { balances[who] = 0; }
  }
}
'''


def test_a_mapping_entry_read_twice_is_hoisted_and_its_write_stays_on_storage():
    """SmartBugs keeps balances in mappings; the scalar-only rule never fired on it."""
    from solsmith.agents.patcher import DeterministicPatcher as D

    out = D._cache_repeated_reads(_DAO, "collect", "Bank")
    body = out[out.find("function collect"):out.find("function once")]
    assert "uint _balances_msg_sender = balances[msg.sender];" in body
    assert "if (_balances_msg_sender >= am && _balances_msg_sender > 0)" in body
    assert "balances[msg.sender] -= am;" in body


def test_one_read_and_one_write_saves_nothing_and_is_left_alone():
    from solsmith.agents.patcher import DeterministicPatcher as D

    assert D._cache_repeated_reads(_DAO, "once", "Bank") == _DAO


def test_a_key_that_is_a_local_is_not_hoisted_above_its_declaration():
    from solsmith.agents.patcher import DeterministicPatcher as D

    assert D._cache_repeated_reads(_DAO, "local", "Bank") == _DAO


# ------------------------------------------------------------ nonreentrant guard

_CASHOUT = '''pragma solidity ^0.4.19;
contract Base {
    function payout(uint am) public {
        if (msg.sender.call.value(am)()) { am = 0; }
    }
}
contract Bank is Base {
    mapping (address => uint) public balances;
    function CashOut(uint _am)
    {
        if (msg.sender.call.value(_am)()) { balances[msg.sender] -= _am; }
    }
    function get() public returns (uint) { if (balances[msg.sender] > 0) return 1; return 0; }
}
library L { function f() internal {} }
'''


def test_the_mutex_goes_on_the_function_and_is_defined_once_in_its_contract():
    from solsmith.agents.patcher import DeterministicPatcher as D

    out = D._guard_reentry(_CASHOUT, "CashOut", "Bank")
    assert "function CashOut(uint _am) solsmithNonReentrant {" in out
    bank = out[out.find("contract Bank"):]
    assert bank.count("modifier solsmithNonReentrant()") == 1
    out = D._guard_reentry(out, "get", "Bank")
    assert "function get() public solsmithNonReentrant returns (uint)" in out
    assert out.count("modifier solsmithNonReentrant()") == 1
    assert D._guard_reentry(out, "CashOut", "Bank") == out          # idempotent


def test_an_inherited_function_gets_the_modifier_in_the_contract_that_declares_it():
    """A base's modifier is visible to its heirs; a derived contract's is not to its base."""
    from solsmith.agents.patcher import DeterministicPatcher as D

    out = D._guard_reentry(_CASHOUT, "payout", "Bank")
    base = out[out.find("contract Base"):out.find("contract Bank")]
    assert "modifier solsmithNonReentrant()" in base
    assert "solsmithNonReentrant public {" not in out
    assert "function payout(uint am) public solsmithNonReentrant {" in out


def test_the_lock_lives_outside_the_compiler_allocated_layout():
    """A `bool` state variable would shift every variable of an heir by one slot."""
    from solsmith.agents.patcher import DeterministicPatcher as D

    out = D._guard_reentry(_CASHOUT, "CashOut", "Bank")
    assert "bool " not in out
    assert D._LOCK_SLOT in out and "sload(slot)" in out and "sstore(slot, 0)" in out


# ------------------------------------------------------------ cached array length

_LOOPS = '''pragma solidity ^0.4.24;
contract Gov {
    address[] public creditors;
    uint[] public amounts;
    function pay() public {
        uint total = 0;
        for (uint i = 0; i < creditors.length; i++) {
            total += amounts[i];
        }
    }
    function grow() public {
        for (uint i = 0; i < creditors.length; i++) { creditors.push(msg.sender); }
    }
    function shrink() public {
        for (uint i = 0; i < amounts.length; i++) { amounts.length--; }
    }
    function wipe() public {
        for (uint i = 0; i < amounts.length; i++) { delete amounts; }
    }
}
'''


def test_a_loop_bound_read_from_storage_is_read_once():
    from solsmith.agents.patcher import DeterministicPatcher as D

    out = D._cache_array_length(_LOOPS, "pay", "Gov")
    pay = out[out.find("function pay"):out.find("function grow")]
    assert "uint256 _creditors_length = creditors.length;" in pay
    assert "for (uint i = 0; i < _creditors_length; i++)" in pay
    assert D._cache_array_length(out, "pay", "Gov") == out          # not twice


def test_a_loop_that_changes_the_length_keeps_reading_it():
    """push, pop, 0.4.x's `length--` and `delete` all make a cached bound wrong."""
    from solsmith.agents.patcher import DeterministicPatcher as D

    for fn in ("grow", "shrink", "wipe"):
        assert D._cache_array_length(_LOOPS, fn, "Gov") == _LOOPS, fn


_SCALARS = '''pragma solidity ^0.4.24;
contract Owned {
    address public owner;
    uint public count;
    function check(address who) public view returns (bool) {
        return who == owner || msg.sender == owner;
    }
    function bump() public {
        if (count > 0) { count++; }
        count += count;
    }
}
'''


def test_a_cached_scalar_keeps_its_type():
    """`uint256 _owner = owner;` does not compile on any compiler line."""
    from solsmith.agents.patcher import DeterministicPatcher as D

    out = D._cache_repeated_reads(_SCALARS, "check", "Owned")
    assert "address _owner = owner;" in out
    assert "return who == _owner || msg.sender == _owner;" in out


def test_increment_and_delete_keep_writing_storage():
    from solsmith.agents.patcher import DeterministicPatcher as D

    out = D._cache_repeated_reads(_SCALARS, "bump", "Owned")
    bump = out[out.find("function bump"):]
    assert "count++" in bump and "_count++" not in bump
    assert "count += _count;" in bump


# ------------------------------------------------- owner introduced, overflow shapes

_OWNERLESS = '''pragma solidity ^0.4.24;
contract SimpleSuicide {
  function sudicideAnyone() {
    selfdestruct(msg.sender);
  }
}
'''


def test_a_contract_with_no_owner_gets_one_initialised_to_its_deployer():
    """`sudicideAnyone()` planned access control and no-opped for want of an owner."""
    from solsmith.agents.patcher import DeterministicPatcher as D

    out = D._guard_owner(_OWNERLESS, "sudicideAnyone", "SimpleSuicide")
    assert "require(msg.sender == solsmithOwner);" in out
    assert out.count("address private solsmithOwner = msg.sender;") == 1
    # appended after the contract's existing declarations, inside the contract
    assert out.index("solsmithOwner = msg.sender") > out.index("function sudicideAnyone")
    assert out.rstrip().endswith("}")
    assert D._guard_owner(out, "sudicideAnyone", "SimpleSuicide") == out


_WRAPS = '''pragma solidity ^0.4.24;
contract W {
    uint[] codes;
    mapping(uint => uint) m;
    uint count;
    function pop() public { codes.length--; }
    function inc() public { count++; }
    function grow(uint key) public {
        if (codes.length <= key) {
            codes.length = key + 1;
        }
    }
}
'''


def test_the_overflow_guard_covers_decrement_increment_and_assigned_sums():
    from solsmith.agents.patcher import DeterministicPatcher as D

    assert "require(codes.length > 0);\n" in D._guard_overflow(_WRAPS, "pop", "W")
    assert "require(count + 1 > count);" in D._guard_overflow(_WRAPS, "inc", "W")
    assert "require(key + 1 >= key);" in D._guard_overflow(_WRAPS, "grow", "W")


# ------------------------------------------------------------- stale blockhash window

_STALE = '''pragma solidity ^0.4.24;
contract Predict {
    struct guess { uint block; bytes32 guess; }
    mapping(address => guess) guesses;
    function settle() public {
        require(block.number > guesses[msg.sender].block);
        bytes32 answer = blockhash(guesses[msg.sender].block);
        guesses[msg.sender].block = 0;
    }
    function recent() public view returns (bytes32) {
        return blockhash(block.number - 1);
    }
}
'''


def test_a_stored_block_number_is_checked_against_the_window_before_its_hash_is_read():
    """`blockhash(n)` is zero more than 256 blocks back: a guess of zero wins by waiting."""
    from solsmith.agents.patcher import DeterministicPatcher as D

    out = D._guard_blockhash_window(_STALE, "settle", "Predict")
    settle = out[out.find("function settle"):out.find("function recent")]
    guard = ("require(guesses[msg.sender].block < block.number && "
             "block.number - (guesses[msg.sender].block) <= 256);")
    assert guard in settle
    assert settle.index(guard) < settle.index("bytes32 answer = blockhash(")
    assert D._guard_blockhash_window(out, "settle", "Predict") == out


def test_the_previous_block_is_always_in_window_and_left_alone():
    from solsmith.agents.patcher import DeterministicPatcher as D

    assert D._guard_blockhash_window(_STALE, "recent", "Predict") == _STALE


# ------------------------------------------------------------------ pull over push

_AUCTION = '''pragma solidity ^0.4.24;
contract DosAuction {
  address currentFrontrunner;
  uint currentBid;
  function bid() payable {
    require(msg.value > currentBid);
    if (currentFrontrunner != 0) {
      require(currentFrontrunner.send(currentBid));
    }
    currentFrontrunner = msg.sender;
    currentBid = msg.value;
  }
  function refundMe(uint a) public { msg.sender.transfer(a); }
}
'''


def test_a_blocking_refund_becomes_a_credit_the_payee_withdraws():
    """A frontrunner whose contract refuses the refund froze the auction for everyone."""
    from solsmith.agents.patcher import DeterministicPatcher as D

    out = D._pull_over_push(_AUCTION, "bid", "DosAuction")
    assert "solsmithOwed[currentFrontrunner] += currentBid;" in out
    assert "currentFrontrunner.send(" not in out
    assert out.count("mapping(address => uint256) public solsmithOwed;") == 1
    w = out[out.find("function solsmithWithdrawOwed"):]
    # checks-effects-interactions inside the withdrawal: zeroed before it pays
    assert w.index("solsmithOwed[msg.sender] = 0;") < w.index("msg.sender.transfer(amount);")


def test_a_payment_to_the_caller_blocks_nobody_else_and_is_left_alone():
    from solsmith.agents.patcher import DeterministicPatcher as D

    assert D._pull_over_push(_AUCTION, "refundMe", "DosAuction") == _AUCTION


def test_a_post_increment_is_not_read_as_an_addition():
    """`ret = x.length++;` emitted `require(x.length + + >= x.length);`, which does not parse."""
    from solsmith.agents.patcher import DeterministicPatcher as D

    src = ("pragma solidity ^0.4.24;\ncontract P {\n    uint[] xs;\n"
           "    function grow() public returns (uint ret) {\n"
           "        ret = xs.length++;\n    }\n}\n")
    out = D._guard_overflow(src, "grow", "P")
    assert "+ +" not in out


def test_a_cached_read_is_a_state_variable_of_this_contract_not_a_later_local():
    """PandaCore hoisted `address _owner = owner;` where `owner` is a local declared later
    -- the `address public owner` it matched belonged to another contract in the file."""
    from solsmith.agents.patcher import DeterministicPatcher as D

    src = ("pragma solidity ^0.4.24;\ncontract Other { address public owner; }\n"
           "contract Core {\n    mapping(uint => address) idToOwner;\n"
           "    function f(uint id) public view returns (bool) {\n"
           "        address owner = idToOwner[id];\n"
           "        return owner != address(0) && owner != msg.sender;\n    }\n}\n")
    assert D._cache_repeated_reads(src, "f", "Core") == src


def test_no_local_is_added_to_a_function_already_near_the_stack_limit():
    """One more local in a large function is `Stack too deep` (spank_chain_payment)."""
    from solsmith.agents.patcher import DeterministicPatcher as D

    params = ", ".join(f"uint p{i}" for i in range(9))
    src = ("pragma solidity ^0.4.24;\ncontract Big {\n    uint public total;\n"
           f"    function f({params}) public {{\n"
           "        if (total > 0) { p0 = total + total; }\n    }\n}\n")
    assert D._cache_repeated_reads(src, "f", "Big") == src
