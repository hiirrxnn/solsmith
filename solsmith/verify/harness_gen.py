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


@dataclass
class Entrypoint:
    name: str
    sig: str                                   # canonical, e.g. "transfer(address,uint256)"
    params: list[tuple[str, str]] = field(default_factory=list)   # (solidity type, arg name)
    is_payable: bool = False
    is_view: bool = False

    @property
    def decl(self) -> str:
        return ", ".join(f"{t} {n}" for t, n in self.params)

    @property
    def call_args(self) -> str:
        return "".join(f", {n}" for _, n in self.params)


def entrypoints(contract) -> list[Entrypoint]:
    """Fuzzable public/external functions of a Slither contract."""
    out: list[Entrypoint] = []
    for fn in contract.functions_entry_points:
        if fn.is_constructor or fn.is_fallback or fn.is_receive:
            continue
        types = [abi_type(str(p.type)) for p in fn.parameters]
        if not all(is_fuzzable(t) for t in types):
            continue
        out.append(Entrypoint(
            name=fn.name,
            sig=f"{fn.name}({','.join(types)})",
            params=[(t, f"a{i}") for i, t in enumerate(types)],
            is_payable=bool(fn.payable),
            is_view=bool(fn.view or fn.pure),
        ))
    return out


_CTOR_DEFAULTS = {
    "address": "address(this)", "bool": "true", "string": '"s"', "bytes": "hex\"\"",
}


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
# Templates
# --------------------------------------------------------------------------------------

_HEADER = """// SPDX-License-Identifier: UNLICENSED
pragma solidity {pragma};

import "forge-std/Test.sol";
import {{{orig} as Orig}} from "{orig_path}";
import {{{patched} as Patched}} from "{patched_path}";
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
            assertEq(
                vm.load(address(a), bytes32(slot)),
                vm.load(address(b), bytes32(slot)),
                "storage divergence"
            );
        }}
    }}
"""

_STRICT_TEMPLATE = _HEADER + """
/// Auto-generated by SolSmith. Mode: STRICT.
/// Obligation: for every input, the patched contract is observationally identical to
/// the original. Gas is excluded by construction -- it is the quantity we changed.
contract {name} is Test {{
    Orig    internal a;
    Patched internal b;

    address internal constant BENIGN = address(0xB0B);

    function setUp() public {{
        a = new Orig({ctor_args});
        b = new Patched({ctor_args});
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

_CONDITIONAL_TEMPLATE = _HEADER + """import {{Attacker}} from "./SolSmithAttacker.sol";

/// Auto-generated by SolSmith. Mode: CONDITIONAL.
/// Two obligations, and both must hold:
///   testDiff_*  benign domain      -> original and patched agree
///   testAdv_*   adversarial domain -> original is exploitable, patched is not
/// The second is what distinguishes a repair from a no-op. No prior smart-contract
/// repair system asserts it.
contract {name} is Test {{
    Orig     internal a;
    Patched  internal b;
    Attacker internal atkA;
    Attacker internal atkB;

    address internal constant BENIGN = address(0xB0B);

    function setUp() public {{
        a = new Orig({ctor_args});
        b = new Patched({ctor_args});
        // One attacker per target: `attack` records state, and sharing an instance
        // across both contracts would let the first run's residue decide the second.
        atkA = new Attacker();
        atkB = new Attacker();
        vm.deal(BENIGN, 100 ether);
        vm.deal(address(atkA), 100 ether);
        vm.deal(address(atkB), 100 ether);
{seed_calls}    }}

{diff_tests}
{adv_tests}
{storage_helper}}}
"""

_DIFF_TEST = """    function testDiff_{fn}({decl}) public {{
        vm.startPrank(BENIGN);

        vm.recordLogs();
        (bool okA, bytes memory retA) = address(a).call(
            abi.encodeWithSignature("{sig}"{args}));
        Vm.Log[] memory logsA = vm.getRecordedLogs();

        vm.recordLogs();
        (bool okB, bytes memory retB) = address(b).call(
            abi.encodeWithSignature("{sig}"{args}));
        Vm.Log[] memory logsB = vm.getRecordedLogs();

        vm.stopPrank();

        assertEq(okA, okB, "revert status divergence");
        if (okA) {{
            assertEq(keccak256(retA), keccak256(retB), "returndata divergence");
        }}
        _assertLogsEq(logsA, logsB);
        _assertStorageEq();
    }}
"""

_ADV_TEST = """    /// The original must fall to the exploit; the patched must survive it.
    /// Derived from Slither finding: {detector} on {target}
    function testAdv_{fn}() public {{
        bool exploitedOriginal = atkA.attack(address(a));
        assertTrue(exploitedOriginal, "original was not exploitable: repair is vacuous");

        bool exploitedPatched = atkB.attack(address(b));
        assertFalse(exploitedPatched, "patched contract remains exploitable");
    }}
"""


_CHECK_TEST = """    /// Symbolic twin of testDiff_{fn}, for tier 3. `halmos` runs functions named
    /// `check_*`; forge runs functions named `test*`. The two prefixes let one harness
    /// carry both obligations without either tool running the other's.
    ///
    /// The storage sweep is deliberately absent: `vm.load` over a concrete slot range is
    /// a cheatcode loop, and forcing a symbolic engine through it buys nothing that the
    /// returndata and revert-status comparison does not already imply for these patterns.
    function check_Diff_{fn}({decl}) public {{
        (bool okA, bytes memory retA) = address(a).call(
            abi.encodeWithSignature("{sig}"{args}));
        (bool okB, bytes memory retB) = address(b).call(
            abi.encodeWithSignature("{sig}"{args}));

        assertEq(okA, okB);
        if (okA) {{
            assertEq(keccak256(retA), keccak256(retB));
        }}
    }}
"""


def render_check_tests(eps: list[Entrypoint]) -> str:
    """Symbolic obligations, one per fuzzable entrypoint."""
    return "\n".join(
        _CHECK_TEST.format(fn=e.name, decl=e.decl, sig=e.sig, args=e.call_args)
        for e in eps
    )


def render_diff_tests(eps: list[Entrypoint]) -> str:
    return "\n".join(
        _DIFF_TEST.format(fn=e.name, decl=e.decl, sig=e.sig, args=e.call_args)
        for e in eps
    )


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
    """
    payable_noarg = [e for e in eps if e.is_payable and not e.params]
    if not payable_noarg:
        return "        vm.deal(address(a), 10 ether);\n        vm.deal(address(b), 10 ether);\n"
    lines = []
    for e in payable_noarg:
        lines.append(f'        vm.prank(BENIGN);\n'
                     f'        (bool sa{e.name}, ) = address(a).call{{value: {amount}}}(\n'
                     f'            abi.encodeWithSignature("{e.sig}"));\n'
                     f'        vm.prank(BENIGN);\n'
                     f'        (bool sb{e.name}, ) = address(b).call{{value: {amount}}}(\n'
                     f'            abi.encodeWithSignature("{e.sig}"));\n'
                     f'        assertEq(sa{e.name}, sb{e.name}, "seed divergence");\n')
    return "".join(lines)


def generate(name: str, mode: EquivalenceMode, orig: str, patched: str,
             orig_path: str, patched_path: str,
             functions: list[Entrypoint] | list[dict],
             findings: list[dict] | None = None, pragma: str = "^0.8.20",
             ctor_args: str = "", n_slots: int = 16) -> str:
    """Render a differential harness.

    `functions` accepts `Entrypoint`s or the legacy dict form
    {"name", "sig", "params", "args"}.
    `findings` entries: {"detector", "target", "fn"} -- one adversarial test each.
    """
    eps = [e if isinstance(e, Entrypoint) else Entrypoint(
        name=e["name"], sig=e["sig"],
        params=[(p.strip().split()[0], p.strip().split()[-1])
                for p in e.get("params", "").split(",") if p.strip()],
    ) for e in functions]

    common = dict(pragma=pragma, orig=orig, patched=patched, orig_path=orig_path,
                  patched_path=patched_path, name=name, ctor_args=ctor_args,
                  diff_tests=render_diff_tests(eps),
                  storage_helper=_LOG_HELPER + _STORAGE_HELPER.format(n_slots=n_slots))

    common["seed_calls"] = render_seed_calls(eps)

    if mode is EquivalenceMode.STRICT:
        # Only STRICT carries symbolic twins. CONDITIONAL's obligation is existential
        # ("some adversarial input diverges"), and a symbolic engine proving a universal
        # says nothing about it.
        return _STRICT_TEMPLATE.format(**common, check_tests=render_check_tests(eps))

    adv = "\n".join(
        _ADV_TEST.format(fn=f.get("fn", f"case{i}"), detector=f.get("detector", "?"),
                         target=f.get("target", "?"))
        for i, f in enumerate(findings or [])
    )
    return _CONDITIONAL_TEMPLATE.format(**common, adv_tests=adv)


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
    bool    internal succeeded;

    function attack(address t) external payable returns (bool) {
        target = t; depth = 0; succeeded = false;
        (bool ok, ) = t.call{value: 1 ether}(abi.encodeWithSignature("__FUND_SIG__"));
        if (!ok) return false;
        (ok, ) = t.call(abi.encodeWithSignature("__DRAIN_SIG__"));
        return succeeded;
    }

    receive() external payable {
        if (depth < 2) {
            depth++;
            (bool ok, ) = target.call(abi.encodeWithSignature("__DRAIN_SIG__"));
            if (ok) succeeded = true;   // re-entered before state was finalised
        }
    }
}
"""

ACCESS_CONTROL_ATTACKER = _ATTACKER_HEADER + """
contract Attacker {
    /// Succeeds iff an unauthorised caller can mutate privileged state. The attacker is
    /// never granted a role, so any accepted call is by definition unprotected.
    function attack(address t) external payable returns (bool) {
        string[4] memory probes = [
            "initialize(address)", "setOwner(address)",
            "transferOwnership(address)", "grantRole(bytes32,address)"
        ];
        for (uint256 i = 0; i < probes.length; ++i) {
            bytes memory payload = i == 3
                ? abi.encodeWithSignature(probes[i], bytes32(0), address(this))
                : abi.encodeWithSignature(probes[i], address(this));
            (bool ok, ) = t.call(payload);
            if (ok) return true;
        }
        return false;
    }

    receive() external payable {}
}
"""

UNCHECKED_CALL_ATTACKER = _ATTACKER_HEADER + """
contract Attacker {
    /// Always reverts on receive. A target that ignores the return value of a low-level
    /// send will proceed as though payment succeeded; one that checks will revert.
    bool internal reject = true;

    function attack(address t) external payable returns (bool) {
        (bool ok, ) = t.call{value: 1 ether}(abi.encodeWithSignature("deposit()"));
        if (!ok) return false;
        (bool sent, ) = t.call(abi.encodeWithSignature("withdraw()"));
        // Exploit succeeds when the target reports success despite delivery failing.
        return sent;
    }

    receive() external payable {
        if (reject) revert("refuse");
    }
}
"""

WEAK_RANDOMNESS_ATTACKER = _ATTACKER_HEADER + """
contract Attacker {
    /// Succeeds iff the outcome is predictable from block state the caller can observe
    /// in the same transaction -- which is exactly what block.timestamp entropy means.
    function attack(address t) external payable returns (bool) {
        (bool ok, bytes memory ret) = t.call(abi.encodeWithSignature("draw()"));
        if (!ok || ret.length < 32) return false;
        uint256 observed = abi.decode(ret, (uint256));
        uint256 predicted = uint256(
            keccak256(abi.encodePacked(block.timestamp, block.prevrandao))
        );
        return observed == predicted;
    }

    receive() external payable {}
}
"""

# Slither detector id -> adversarial actor. The planner picks the class from the finding
# that motivated the repair; unknown detectors fall back to reentrancy, the most common
# and the only one with an unambiguous exploit signature.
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
    "weak-prng": WEAK_RANDOMNESS_ATTACKER,
    "timestamp": WEAK_RANDOMNESS_ATTACKER,
    "block-other-parameters": WEAK_RANDOMNESS_ATTACKER,
}

ATTACKER_STUB = REENTRANCY_ATTACKER          # backwards-compatible alias


def select_attacker(findings: list[dict] | None,
                    fund_sig: str = "deposit()", drain_sig: str = "withdraw()") -> str:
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
    src = REENTRANCY_ATTACKER
    for f in findings or []:
        chosen = ATTACKER_BY_DETECTOR.get(f.get("detector", ""))
        if chosen:
            src = chosen
            break
    return src.replace("__FUND_SIG__", fund_sig).replace("__DRAIN_SIG__", drain_sig)


def discover_actor_signatures(eps: list[Entrypoint],
                              drain_hint: str = "") -> tuple[str, str]:
    """Pick the (fund, drain) pair the adversarial actor should drive.

    Fund: a payable entrypoint taking no arguments -- the way value gets in.
    Drain: the function under repair when it takes no arguments, else any no-argument
    non-payable entrypoint, which is the shape a withdrawal has.
    """
    fund = next((e.sig for e in eps if e.is_payable and not e.params), "deposit()")
    if drain_hint and drain_hint.endswith("()"):
        return fund, drain_hint
    drain = next((e.sig for e in eps
                  if not e.is_payable and not e.params and not e.is_view), "withdraw()")
    return fund, drain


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
               drain_hint: str = "") -> Path:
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

    source = generate(
        name=f"SolSmith{contract}Diff", mode=mode, orig=contract, patched=contract,
        orig_path=f"./orig/{contract}.sol", patched_path=f"./patched/{contract}.sol",
        functions=eps, findings=findings, pragma=pragma, ctor_args=ctor_args,
        n_slots=n_slots,
    )
    fund_sig, drain_sig = discover_actor_signatures(eps, drain_hint)
    return write_harness(
        out_dir, f"SolSmith{contract}Diff", source,
        include_attacker=mode is EquivalenceMode.CONDITIONAL,
        attacker_source=select_attacker(findings, fund_sig, drain_sig),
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
        c = new {contract}({ctor_args});
        vm.deal(USER, 100 ether);
{seed}    }}

{probes}}}
"""

_GAS_PROBE_FN = """    function testGas_{fn}({decl}) public {{
        vm.prank(USER);
        (bool ok, ) = address(c).call{{value: {value}}}(
            abi.encodeWithSignature("{sig}"{args}));
        ok;   // a reverting entrypoint still costs gas, and that cost is comparable
    }}
"""


def gas_probe(contract: str, eps: list[Entrypoint], ctor_args: str = "",
              pragma: str = "^0.8.20") -> str:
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
                             seed=seed, probes=probes)


def write_gas_probe(out_dir: Path, contract: str, eps: list[Entrypoint],
                    ctor_args: str = "") -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"SolSmith{contract}Gas.t.sol"
    path.write_text(gas_probe(contract, eps, ctor_args))
    return path
