"""Fact extraction against hand-labelled fixtures, on real compiled Solidity.

These are the tests that matter. Everything upstream of here can be unit-tested with
synthetic FunctionFacts, which proves the logic but not that the logic ever sees correct
inputs. These run Slither over real contracts and assert the extracted facts match what a
human reading the source would say.

Requires a working solc. On a machine without one, `tools/solc-shim.js` provides a
solc-js-backed substitute; see tools/README.md.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
FIXTURES = ROOT / "fixtures"

slither_available = True
try:
    import slither  # noqa: F401
except ImportError:
    slither_available = False

pytestmark = pytest.mark.skipif(
    not slither_available or shutil.which("solc") is None,
    reason="needs slither-analyzer and a solc on PATH (see tools/solc-shim.js)",
)


@pytest.fixture(scope="module")
def vault():
    from solsmith.kg.facts import extract_facts
    return extract_facts(FIXTURES / "Vault.sol")


@pytest.fixture(scope="module")
def loops():
    from solsmith.kg.facts import extract_facts
    return extract_facts(FIXTURES / "Loops.sol")


@pytest.fixture(scope="module")
def roles():
    from solsmith.kg.facts import extract_facts
    return extract_facts(FIXTURES / "Roles.sol")


@pytest.fixture(scope="module")
def packing():
    from solsmith.kg.facts import extract_facts
    return extract_facts(FIXTURES / "Packing.sol")


# ─────────────────────────────────────────────────────────────── Vault

def test_cei_violation_detected(vault):
    """withdraw() writes state after an external call; the other two do not."""
    assert vault.facts["Vault.withdraw()"].state_write_after_call is True
    assert vault.facts["Vault.deposit()"].state_write_after_call is False
    assert vault.facts["Vault.ratio(uint256)"].state_write_after_call is False


def test_reentrancy_property_lost_only_where_the_bug_is(vault):
    """The S2 safety exclusion is only meaningful if HOLDS is accurate per function."""
    assert "reentrancy_safe" not in vault.facts["Vault.withdraw()"].holds_properties
    assert "cei_compliant" not in vault.facts["Vault.withdraw()"].holds_properties
    assert "reentrancy_safe" in vault.facts["Vault.ratio(uint256)"].holds_properties
    assert "reentrancy_safe" in vault.facts["Vault.deposit()"].holds_properties


def test_external_call_counted(vault):
    assert vault.facts["Vault.withdraw()"].n_external_calls >= 1
    assert vault.facts["Vault.ratio(uint256)"].n_external_calls == 0


def test_revert_strings_counted(vault):
    assert vault.facts["Vault.withdraw()"].revert_string_count == 2
    assert vault.facts["Vault.deposit()"].revert_string_count == 0


def test_repeated_state_read(vault):
    reads = vault.facts["Vault.ratio(uint256)"].repeated_state_reads
    assert reads.get("totalDeposits", 0) >= 2


def test_constructor_only_state_var(vault):
    assert "factory" in vault.facts["Vault.withdraw()"].statevars_written_only_in_ctor
    assert "totalDeposits" not in vault.facts["Vault.withdraw()"].statevars_written_only_in_ctor


def test_payable_flag(vault):
    assert vault.facts["Vault.deposit()"].is_payable is True
    assert vault.facts["Vault.withdraw()"].is_payable is False


# ─────────────────────────────────────────────────────────────── Loops

def test_loop_length_reread(loops):
    """total() re-reads a *storage* array length; the calldata/memory ones do not."""
    assert loops.facts["Loops.total()"].loop_rereads_length is True


def test_bounded_loop_counter(loops):
    for sig in ("Loops.total()", "Loops.sumMemory(uint256[])", "Loops.sumCalldata(uint256[])"):
        assert loops.facts[sig].has_loop is True
        assert loops.facts[sig].bounded_loop_counter is True


def test_calldata_candidate_discrimination(loops):
    """The interesting case: three loops over an array, only one eligible for calldata."""
    assert loops.facts["Loops.sumMemory(uint256[])"].readonly_ref_params == ["xs"]
    # already calldata -> nothing to offer
    assert loops.facts["Loops.sumCalldata(uint256[])"].readonly_ref_params == []
    # mutates the parameter -> calldata would not compile
    assert loops.facts["Loops.normalise(uint256[])"].readonly_ref_params == []


# ─────────────────────────────────────────────────────────────── Roles

def test_unguarded_initializer(roles):
    assert roles.facts["Roles.initialize(address)"].unguarded_initializer is True
    assert roles.facts["Roles.setMinter(address,bool)"].unguarded_initializer is False


def test_authorisation_discrimination(roles):
    """setMinter has no gate; setPauser checks msg.sender. Same shape otherwise."""
    assert roles.facts["Roles.setMinter(address,bool)"].unprotected_mutation is True
    assert roles.facts["Roles.setPauser(address,bool)"].unprotected_mutation is False


def test_unchecked_lowlevel_call(roles):
    assert roles.facts["Roles.sweep(address)"].unchecked_lowlevel is True
    assert "return_checked" not in roles.facts["Roles.sweep(address)"].holds_properties


def test_timestamp_dependence(roles):
    assert roles.facts["Roles.isExpired(address)"].timestamp_in_branch is True
    assert "no_weak_randomness" not in roles.facts["Roles.isExpired(address)"].holds_properties
    assert "no_weak_randomness" in roles.facts["Roles.setMinter(address,bool)"].holds_properties


def test_parallel_bool_mappings(roles):
    assert roles.facts["Roles.setMinter(address,bool)"].parallel_bool_mappings == 3


# ─────────────────────────────────────────────────────────────── Packing

def test_slot_arithmetic():
    from solsmith.kg.facts import _slots_optimal, _slots_sequential
    assert _slots_sequential([128, 256, 128]) == 3      # declaration order wastes a slot
    assert _slots_optimal([128, 256, 128]) == 2
    assert _slots_sequential([128, 64, 64]) == 1        # already one slot
    assert _slots_optimal([128, 64, 64]) == 1


def test_only_the_badly_ordered_struct_is_packable(packing):
    """A false positive here would mean proposing a rewrite that saves nothing."""
    facts = packing.facts["Packing.setBad(uint128,uint256,uint128)"]
    assert "Bad" in facts.packable_structs
    assert "Good" not in facts.packable_structs


def test_co_access_gates_the_packing_pattern(packing):
    """setGood touches only the already-optimal struct, so nothing is co-accessed."""
    assert packing.facts["Packing.setGood(uint128,uint64,uint64)"].co_accessed_structs == []
    assert "Bad" in packing.facts["Packing.readBad()"].co_accessed_structs


# ─────────────────────────────────────────────────────────────── integration

def test_retrieval_fires_correctly_on_real_extraction(vault):
    """The end-to-end claim: real Slither facts drive the constrained retriever.

    withdraw() has a CEI violation, so the repair must be a candidate and the storage
    caching optimization must be excluded as conflicting with it.
    """
    from solsmith.kg.patterns import load_patterns, load_preconditions
    from solsmith.retrieval.planner import PatchPlanner
    from solsmith.retrieval.retriever import ConstrainedRetriever

    facts = vault.facts["Vault.withdraw()"]
    r = ConstrainedRetriever(None, load_patterns(), load_preconditions()).retrieve(facts)
    ids = {c.pattern.id for c in r.candidates}
    assert "vuln.cei_reorder" in ids, r.excluded

    plan = PatchPlanner(alpha=0.5, beta=0.5).plan(r)
    assert "vuln.cei_reorder" in plan.pattern_ids
    # a repair in the plan forces the conditional oracle
    assert plan.equivalence_mode.value == "CONDITIONAL"
    # never both sides of an antagonistic pair
    assert not {"gas.storage_to_memory_cache", "vuln.cei_reorder"} <= set(plan.pattern_ids)


def test_safety_exclusion_fires_on_real_extraction(loops):
    """total() holds overflow_checked, so `unchecked` must be refused for it."""
    from solsmith.kg.patterns import load_patterns, load_preconditions
    from solsmith.retrieval.retriever import ConstrainedRetriever

    facts = loops.facts["Loops.total()"]
    assert "overflow_checked" in facts.holds_properties
    r = ConstrainedRetriever(None, load_patterns(), load_preconditions()).retrieve(facts)
    assert "gas.unchecked_increment" in r.excluded
    assert "overflow_checked" in r.excluded["gas.unchecked_increment"]
    # but the array-length cache is applicable and must survive
    assert "gas.cached_array_length" in {c.pattern.id for c in r.candidates}


def test_calldata_pattern_offered_only_where_eligible(loops):
    from solsmith.kg.patterns import load_patterns, load_preconditions
    from solsmith.retrieval.retriever import ConstrainedRetriever

    ret = ConstrainedRetriever(None, load_patterns(), load_preconditions())
    eligible = ret.retrieve(loops.facts["Loops.sumMemory(uint256[])"])
    mutating = ret.retrieve(loops.facts["Loops.normalise(uint256[])"])
    assert "gas.calldata_over_memory" in {c.pattern.id for c in eligible.candidates}
    assert "gas.calldata_over_memory" in mutating.excluded


# ─────────────────────────────────────────────── regressions found by running on real code

def test_guarded_may_violate_does_not_over_fire(vault):
    """Regression: the safety exclusion used to refuse storage caching everywhere.

    `ratio()` is a view function with no external call, so a cached SLOAD cannot go stale
    -- there is no re-entry vector. An unguarded MAY_VIOLATE edge excluded it anyway,
    which removed the optimization from exactly the functions where it is safest.
    The edge now carries a `when: [has_external_call]` guard.
    """
    from solsmith.kg.patterns import load_patterns, load_preconditions
    from solsmith.retrieval.retriever import ConstrainedRetriever

    facts = vault.facts["Vault.ratio(uint256)"]
    assert facts.n_external_calls == 0
    assert "reentrancy_safe" in facts.holds_properties

    r = ConstrainedRetriever(None, load_patterns(), load_preconditions()).retrieve(facts)
    assert "gas.storage_to_memory_cache" not in r.excluded, r.excluded
    assert "gas.storage_to_memory_cache" in {c.pattern.id for c in r.candidates}


def test_guard_still_fires_where_the_risk_is_real():
    """The guard must not disable the exclusion entirely -- with an external call and
    the property still held, the optimization must be refused."""
    from solsmith.kg.patterns import load_patterns, load_preconditions
    from solsmith.retrieval.constraints import FunctionFacts
    from solsmith.retrieval.retriever import ConstrainedRetriever

    risky = FunctionFacts(
        fid="x", signature="f()", visibility="external", solc_version="0.8.20",
        n_external_calls=1,                       # re-entry is possible
        repeated_state_reads={"balance": 3},      # caching is applicable
        holds_properties={"reentrancy_safe", "cei_compliant"},
    )
    r = ConstrainedRetriever(None, load_patterns(), load_preconditions()).retrieve(risky)
    assert "gas.storage_to_memory_cache" in r.excluded
    assert "reentrancy_safe" in r.excluded["gas.storage_to_memory_cache"]


def test_contract_scoped_patterns_are_planned_once(vault):
    """Regression: immutable promotion was offered once per function.

    `statevars_written_only_in_ctor` is a contract-level fact, so a function-scoped
    retrieval proposed the same declaration rewrite for every function in the contract.
    """
    from solsmith.kg.patterns import load_patterns, load_preconditions
    from solsmith.retrieval.retriever import ConstrainedRetriever

    ret = ConstrainedRetriever(None, load_patterns(), load_preconditions())

    for facts in vault.facts.values():
        ids = {c.pattern.id for c in ret.retrieve(facts).candidates}
        assert "gas.immutable_or_constant" not in ids

    contract = ret.retrieve_contract(vault.for_contract("Vault"))
    assert "gas.immutable_or_constant" in {c.pattern.id for c in contract.candidates}


def test_packing_offered_at_contract_scope_only_when_co_accessed(packing):
    from solsmith.kg.patterns import load_patterns, load_preconditions
    from solsmith.retrieval.retriever import ConstrainedRetriever

    ret = ConstrainedRetriever(None, load_patterns(), load_preconditions())
    contract = ret.retrieve_contract(packing.for_contract("Packing"))
    assert "gas.struct_packing" in {c.pattern.id for c in contract.candidates}, contract.excluded


def test_synthesised_constructors_are_not_planned_against(tmp_path):
    """Slither manufactures `slitherConstructorVariables` to hold initialisers.

    It carries facts and detector findings like any real function, so the planner plans
    a repair for it and the loop spends a whole round -- patch, compile, fuzz campaign --
    on code that exists in no source file. On PERSONAL_BANK that was one of six rounds.

    A state variable with an initialiser is what makes Slither emit it, so the fixture
    is written here rather than borrowed, keeping the test independent of which corpus
    files happen to be fetched.
    """
    from solsmith.kg.facts import extract_facts

    src = tmp_path / "Init.sol"
    src.write_text(
        "// SPDX-License-Identifier: MIT\n"
        "pragma solidity ^0.8.20;\n"
        "contract Init {\n"
        "    uint256 public total = 5;\n"
        "    address public owner = msg.sender;\n"
        "    function bump() external { total += 1; }\n"
        "}\n"
    )
    result = extract_facts(str(src))
    keys = list(result.for_contract("Init"))
    assert keys, "no functions extracted at all"
    assert not [k for k in keys if "slitherConstructor" in k], keys
    assert any("bump" in k for k in keys), keys


def test_assigning_msg_sender_is_not_an_authorisation_check(tmp_path):
    """`owner = msg.sender` in a public function is the vulnerability, not a defence.

    Any read of `msg.sender` used to count as protection, so a mistyped constructor
    anyone can call to seize the contract -- SmartBugs' `incorrect_constructor_name1` --
    had `unprotected_mutation` false and `vuln.access_control_modifier` was never
    proposed for it. The whole access-control class verified at 0% because the repair was
    never planned.
    """
    from solsmith.kg.facts import extract_facts

    src = tmp_path / "Missing.sol"
    src.write_text(
        "// SPDX-License-Identifier: MIT\npragma solidity ^0.8.20;\n"
        "contract Missing {\n"
        "    address public owner;\n"
        "    function iamMissing() public { owner = msg.sender; }\n"
        "    function guarded() public { require(msg.sender == owner); owner = address(0); }\n"
        "}\n")
    facts = extract_facts(str(src)).for_contract("Missing")
    unguarded = next(v for k, v in facts.items() if "iamMissing" in k)
    guarded = next(v for k, v in facts.items() if "guarded" in k)
    assert unguarded.unprotected_mutation, "assignment was mistaken for a guard"
    assert not guarded.unprotected_mutation, "a require on msg.sender is a real guard"


def test_access_control_is_proposed_only_where_the_effect_is_privileged(tmp_path):
    """A user-facing function is not an access-control bug for want of a guard.

    `unprotected_mutation` was any ungated public state write, so `deposit()` and
    `withdraw()` qualified and `vuln.access_control_modifier` was proposed on them. The
    ordinary-user probe refuses the resulting lock-outs, but each one spent a round.
    Now a function must also take a role, self-destruct, send the whole balance or send
    to an address the caller chose -- the probe's own licence, stated statically.
    """
    from solsmith.kg.facts import extract_facts

    src = tmp_path / "Bank.sol"
    src.write_text(
        "// SPDX-License-Identifier: MIT\npragma solidity ^0.8.20;\n"
        "contract Bank {\n"
        "    address public owner;\n"
        "    mapping(address => uint256) public balances;\n"
        "    mapping(address => bool) public isAdmin;\n"
        "    function deposit() public payable { balances[msg.sender] += msg.value; }\n"
        "    function withdraw() public { uint256 a = balances[msg.sender];"
        " balances[msg.sender] = 0; payable(msg.sender).transfer(a); }\n"
        "    function setOwner(address o) public { owner = o; }\n"
        "    function grant(address a) public { isAdmin[a] = true; balances[a] = 0; }\n"
        "    function sweep(address payable to) public { balances[to] = 0;"
        " to.transfer(address(this).balance); }\n"
        "    function close() public { require(msg.sender == owner); balances[owner] = 0; }\n"
        "    address public frontrunner;\n"
        "    function bid() public payable { frontrunner = msg.sender; }\n"
        "}\n")
    facts = extract_facts(str(src)).for_contract("Bank")
    flag = {k.split("(")[0].split(".")[-1]: v.unprotected_mutation for k, v in facts.items()}
    assert flag["deposit"] is False and flag["withdraw"] is False
    assert flag["setOwner"] is True and flag["grant"] is True and flag["sweep"] is True
    # An address nothing authorises against is state, not a role: an owner check on an
    # auction's `bid()` locked every bidder but the deployer out.
    assert flag["bid"] is False


_GRANTS = """pragma solidity ^0.4.24;
contract Proxy {
    address owner;
    constructor() public { owner = msg.sender; }
    function forward(address callee, bytes _data) public {
        require(callee.delegatecall(_data));
    }
    function fixedLib(bytes _data) public {
        require(owner.delegatecall(_data));
    }
}
contract Multi {
    mapping(address => address) owners;
    mapping(address => address) referrer;
    function newOwner(address _owner) external returns (bool) {
        owners[_owner] = msg.sender;
        return true;
    }
    function setReferrer(address r) external { referrer[msg.sender] = r; }
}
"""


def test_a_delegatecall_to_a_chosen_address_and_a_granted_role_are_privileged(tmp_path):
    """`Proxy.forward` writes nothing directly and can overwrite every slot;
    `newOwner` grants a role to someone else. Writing your own referrer is ordinary."""
    from solsmith.kg.corpus import solc_for_pragma
    from solsmith.kg.facts import extract_facts

    if solc_for_pragma(_GRANTS) is None:
        pytest.skip("no 0.4.x compiler installed")
    f = tmp_path / "Grants.sol"
    f.write_text(_GRANTS)
    ex = extract_facts(str(f), str(solc_for_pragma(_GRANTS)))
    proxy, multi = ex.for_contract("Proxy"), ex.for_contract("Multi")
    assert proxy["Proxy.forward(address,bytes)"].unprotected_mutation is True
    assert proxy["Proxy.fixedLib(bytes)"].unprotected_mutation is False
    assert multi["Multi.newOwner(address)"].unprotected_mutation is True
    assert multi["Multi.setReferrer(address)"].unprotected_mutation is False


def test_a_blockhash_of_a_stored_block_is_a_stale_read_and_the_previous_block_is_not():
    from types import SimpleNamespace

    from solsmith.kg.facts import FactExtractor

    def fn(src):
        return SimpleNamespace(source_mapping=SimpleNamespace(content=src))

    stale = FactExtractor._stale_blockhash
    assert stale(fn("bytes32 a = blockhash(guesses[msg.sender].block);"))
    assert stale(fn("return block.blockhash(blockIndex);"))
    assert stale(fn("uint h = uint(blockhash(block.number));"))        # current block: zero
    assert not stale(fn("bytes32 a = blockhash(block.number - 1);"))
    assert not stale(fn("bytes32 a = block.blockhash(block.number - 256);"))
    assert stale(fn("bytes32 a = blockhash(block.number - 300);"))


def test_a_payment_blocks_progress_only_where_an_attacker_can_be_the_payee():
    from types import SimpleNamespace

    from solsmith.kg.facts import FactExtractor

    def fn(src):
        return SimpleNamespace(source_mapping=SimpleNamespace(content=src))

    blocking = FactExtractor._blocking_payment
    assert blocking(fn("require(currentFrontrunner.send(currentBid)); "
                       "currentFrontrunner = msg.sender;"))                 # replaced holder
    assert blocking(fn("for (uint x; x < a.length; x++) { require(a[x].send(r[a[x]])); }"))
    assert not blocking(fn("msg.sender.transfer(amount);"))                 # the caller
    assert not blocking(fn("owner.transfer(this.balance);"))                # no attacker seat
    assert not blocking(fn("token.transfer(to, amount);"))                  # ERC-20, two args
