"""FunctionFacts extraction from the Slither IR  (BUILD-OUT #1, now built).

Design decision worth defending in the thesis: this is a *hybrid* extractor.

Where Slither already ships a detector for a condition, we use the detector's verdict
rather than reimplementing the analysis. Several of our gas patterns map one-to-one onto
Slither's own optimization detectors -- `cache-array-length` is exactly the precondition
for `gas.cached_array_length`, and `immutable-states` / `constable-states` are exactly the
precondition for `gas.immutable_or_constant`. Reusing them means the applicability filter
inherits a mature, widely-tested implementation instead of a student reimplementation,
and it makes the provenance of every precondition auditable.

Where no detector exists -- calldata eligibility, struct packability, parallel bool
mappings, repeated state reads -- we walk the IR ourselves. Those walks are the only
original static analysis in the system, and they are deliberately conservative: a
precondition that wrongly reports true costs a wasted refactor round, so each one
under-approximates.

Security properties in `holds_properties` are derived from the *absence* of the witness
detectors declared on each SecurityProperty node. That is what makes the S2 safety
exclusion meaningful: we can only refuse to endanger a property if we know the contract
currently has it.
"""
from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..retrieval.constraints import FunctionFacts

try:
    from slither import Slither
    from slither.core.cfg.node import NodeType
    from slither.core.declarations import Function, SolidityVariableComposed
    from slither.core.solidity_types import ArrayType, ElementaryType, MappingType, UserDefinedType
except ImportError:  # keep the module importable without the toolchain
    Slither = None
    NodeType = Function = SolidityVariableComposed = None
    ArrayType = ElementaryType = MappingType = UserDefinedType = None


# ──────────────────────────────────────────────────────────── detector → fact map

#: Detectors whose presence on a function witnesses a precondition.
DETECTOR_FACTS: dict[str, str] = {
    "reentrancy-eth": "state_write_after_call",
    "reentrancy-no-eth": "state_write_after_call",
    "reentrancy-benign": "state_write_after_call",
    "reentrancy-events": "state_write_after_call",
    "unchecked-lowlevel": "unchecked_lowlevel",
    "unchecked-send": "unchecked_lowlevel",
    "unchecked-transfer": "unchecked_lowlevel",
    "timestamp": "timestamp_in_branch",
    "weak-prng": "timestamp_in_branch",
    "cache-array-length": "loop_rereads_length",
}

#: Detectors that, at contract scope, name state variables writable only in the ctor.
WRITE_ONCE_DETECTORS = {"immutable-states", "constable-states"}

#: Detectors suggesting an entrypoint mutates privileged state without authorisation.
UNPROTECTED_DETECTORS = {"arbitrary-send-eth", "suicidal", "unprotected-upgrade"}

#: Elementary type -> storage width in bits, for struct packing analysis.
_FIXED_WIDTH = re.compile(r"^(u?int|bytes)(\d*)$")


def type_width_bits(t: Any) -> int | None:
    """Storage width of a value type, or None if it is not packable."""
    name = str(t)
    if name == "bool":
        return 8
    if name == "address" or name == "address payable":
        return 160
    m = _FIXED_WIDTH.match(name)
    if not m:
        return None
    kind, size = m.group(1), m.group(2)
    if kind == "bytes":
        return int(size) * 8 if size else None       # bare `bytes` is dynamic
    return int(size) if size else 256                # bare int/uint == 256


def _slots_sequential(widths: list[int]) -> int:
    """Slots Solidity uses laying fields out in declaration order."""
    slots, used = 1, 0
    for w in widths:
        if used + w > 256:
            slots += 1
            used = w
        else:
            used += w
    return slots


def _slots_optimal(widths: list[int]) -> int:
    """Slots achievable after reordering (first-fit-decreasing is optimal enough here)."""
    slots: list[int] = []
    for w in sorted(widths, reverse=True):
        for i, used in enumerate(slots):
            if used + w <= 256:
                slots[i] = used + w
                break
        else:
            slots.append(w)
    return max(1, len(slots))


# ──────────────────────────────────────────────────────────── finding attribution

def count_external_calls(fn) -> int:
    """Number of external calls a function makes, modifiers included.

    Counted per CFG node as low-level plus high-level calls. Slither's
    `Function.external_calls_as_expressions` looks like the obvious API and silently
    returns an empty list on slither 0.11 -- it reports zero external calls for a function
    whose body is plainly `msg.sender.call{value: amt}("")`. Nothing raises, so the only
    symptom is a fact that is quietly false.

    **Modifier bodies count.** A call a modifier makes is a call the function makes: it
    runs on every invocation. Slither's reentrancy detectors already follow modifiers,
    which is where `state_write_after_call` comes from, so counting `fn.nodes` alone made
    the two disagree and produced a self-contradictory precondition set --
    `ModifierEntrancy.airDrop()` holding `no_external_call` *and*
    `write_after_external_call` at once, because its external call is inside
    `supportsToken()`.

    That costs nothing on this corpus today: re-extracting all 419 functions changes this
    count on one and the retrieved candidate set on none, because `vuln.cei_reorder`
    subsumes the guard that the wrong count excluded. It is worth being right anyway,
    because the count reaches past retrieval -- `verify.equivalence.symbolic_eligible`
    gates tier 3 on `n_external_calls == 0`, and the contextual blacklist keys on
    `has_external_call`.

    One implementation, two callers. `kg/corpus.py` carried a byte-identical copy whose
    docstring said "matching `kg/facts.py`" -- a convention that had already drifted once
    by the time anyone looked.
    """
    seen: set[int] = set()
    nodes = list(fn.nodes)
    for mod in getattr(fn, "modifiers", []) or []:
        for n in getattr(mod, "nodes", []) or []:
            if id(n) not in seen:
                seen.add(id(n))
                nodes.append(n)
    return sum(len(n.low_level_calls) + len(n.high_level_calls) for n in nodes)


def finding_function_names(finding: dict) -> set[str]:
    """Which functions a Slither finding is about.

    Findings carry a heterogeneous `elements` list. A function element names the function
    directly; a node element points at its parent function; a variable element may be
    contract-scoped. We collect every function we can attribute and let the caller decide.
    """
    out: set[str] = set()
    for el in finding.get("elements", []):
        if el.get("type") == "function":
            out.add(el.get("name", ""))
        elif el.get("type") == "node":
            parent = (el.get("type_specific_fields") or {}).get("parent") or {}
            if parent.get("type") == "function" and parent.get("name"):
                out.add(parent["name"])
    return {n for n in out if n}


def finding_variable_names(finding: dict) -> set[str]:
    return {
        el.get("name", "")
        for el in finding.get("elements", [])
        if el.get("type") == "variable" and el.get("name")
    }


# ──────────────────────────────────────────────────────────── extractor

@dataclass
class ExtractionResult:
    facts: dict[str, FunctionFacts] = field(default_factory=dict)   # signature -> facts
    findings: list[dict] = field(default_factory=list)
    solc_version: str = "0.0.0"
    contracts: list[str] = field(default_factory=list)
    # contract -> its direct bases, so `for_contract` can resolve inherited functions.
    bases: dict[str, list[str]] = field(default_factory=dict)

    def for_contract(self, name: str) -> dict[str, FunctionFacts]:
        """Every function a round can be planned against for `name`, inherited included.

        Facts are keyed by the contract that *declares* a function, which is right --
        one body, one set of facts, however many contracts inherit it. Filtering on that
        prefix alone was not: `VaultProxy` got `deposit` and `withdraw` and never
        `proxy`, the inherited function holding the unchecked low-level call the file is
        in the corpus for. Three rounds went to the wrong functions and the funnel
        recorded `patcher no-op`.

        Derived-first, so an override shadows the base body it replaces: two declarations
        of one signature are one function, and planning against the shadowed one repairs
        code that never runs. `seen` terminates a cycle, which does not compile but does
        occur in this corpus.
        """
        out: dict[str, FunctionFacts] = {}
        signatures: set[str] = set()
        seen: set[str] = set()
        queue = [name]
        while queue:
            current = queue.pop(0)
            if current in seen:
                continue
            seen.add(current)
            for key, facts in self.facts.items():
                if not key.startswith(f"{current}."):
                    continue
                signature = key.split(".", 1)[1]
                if signature in signatures:
                    continue
                signatures.add(signature)
                out[key] = facts
            queue.extend(self.bases.get(current, []))
        return out


class FactExtractor:
    """Runs Slither once and produces FunctionFacts for every declared function."""

    def __init__(self, target: str | Path, solc_version: str | None = None,
                 manifest_flags: Iterable[str] = ()):
        if Slither is None:
            raise RuntimeError("slither-analyzer is not installed")
        self.target = str(target)
        self.solc_version = solc_version
        self.manifest_flags = set(manifest_flags)

    # ------------------------------------------------------------------ entry point
    def extract(self) -> ExtractionResult:
        sl = Slither(self.target, **({"solc": self.solc_version} if self.solc_version else {}))
        findings = self._run_detectors(sl)
        result = ExtractionResult(findings=findings)
        result.solc_version = self._detect_version(sl)

        # ---- pre-index detector output --------------------------------------------
        by_fact: dict[str, set[str]] = defaultdict(set)          # fact name -> fn names
        for f in findings:
            fact = DETECTOR_FACTS.get(f["check"])
            if fact:
                by_fact[fact] |= finding_function_names(f)

        write_once_vars: set[str] = set()
        unprotected_fns: set[str] = set()
        for f in findings:
            if f["check"] in WRITE_ONCE_DETECTORS:
                write_once_vars |= {n.split(".")[-1] for n in finding_variable_names(f)}
            if f["check"] in UNPROTECTED_DETECTORS:
                unprotected_fns |= finding_function_names(f)

        fired_checks = {f["check"] for f in findings}
        fn_checks: dict[str, set[str]] = defaultdict(set)
        for f in findings:
            for name in finding_function_names(f):
                fn_checks[name].add(f["check"])

        # ---- per contract -----------------------------------------------------------
        for contract in sl.contracts:
            if contract.is_interface:
                continue
            result.contracts.append(contract.name)
            result.bases[contract.name] = [b.name for b in contract.inheritance]

            packable = self._packable_structs(contract)
            n_bool_maps = self._parallel_bool_mappings(contract)
            ctor_only = self._ctor_only_state_vars(contract) | write_once_vars

            for fn in contract.functions_declared:
                if fn.is_constructor or fn.is_fallback or fn.is_receive:
                    continue
                # Slither synthesises `slitherConstructorVariables` to hold
                # state-variable initialisers. It has facts and detector findings like
                # any other function, so the planner happily plans a repair for it and
                # the loop spends a full round -- a patch, a compile, a fuzz campaign --
                # on code that exists in no source file and can never be rewritten.
                if fn.is_constructor_variables:
                    continue
                key = f"{contract.name}.{fn.full_name}"
                facts = self._function_facts(
                    contract, fn, key, result.solc_version,
                    packable=packable, n_bool_maps=n_bool_maps, ctor_only=ctor_only,
                )
                # detector-backed flags
                for fact_name, fns in by_fact.items():
                    if fn.full_name in fns or fn.name in fns:
                        setattr(facts, fact_name, True)
                if fn.full_name in unprotected_fns or fn.name in unprotected_fns:
                    facts.unprotected_mutation = True
                facts.holds_properties = self._holds(fn, fn_checks, fired_checks)
                result.facts[key] = facts

        return result

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _run_detectors(sl) -> list[dict]:
        from slither.detectors import all_detectors

        for name in dir(all_detectors):
            cls = getattr(all_detectors, name)
            if isinstance(cls, type) and hasattr(cls, "ARGUMENT"):
                try:
                    sl.register_detector(cls)
                except Exception as exc:                           # noqa: BLE001
                    # Skipped, but not silently. All 102 register on the pinned Slither,
                    # so this does not fire today -- and if an upgrade broke one, every
                    # finding count, every `holds_properties` set and the tier-1 delta
                    # would shrink by that detector's share with nothing saying why.
                    logging.getLogger(__name__).warning(
                        "slither detector %s did not register and will report nothing: "
                        "%s: %s", name, type(exc).__name__, exc)
        out: list[dict] = []
        for group in sl.run_detectors():
            out.extend(group or [])
        return out

    def _detect_version(self, sl) -> str:
        """Resolve the compiler version actually used.

        crytic-compile exposes it per compilation unit, not on the top-level object;
        pragma directives live on the Slither compilation unit rather than on Slither
        itself. Both moved between releases, hence the belt-and-braces fallbacks -- the
        version matters because ESS evidence is version-weighted.
        """
        if self.solc_version:
            return self.solc_version
        # Each `pass` below falls through to the next strategy on purpose, ending in an
        # explicit "unknown" rather than a guess -- see the comment at the bottom.
        try:
            unit = next(iter(sl.crytic_compile.compilation_units.values()))
            return str(unit.compiler_version.version).split("+")[0]
        except Exception:                                          # noqa: BLE001, S110
            pass
        try:
            for cu in sl.compilation_units:
                for directive in cu.pragma_directives:
                    m = re.search(r"(\d+\.\d+\.\d+)", str(directive))
                    if m:
                        return m.group(1)
        except Exception:                                          # noqa: BLE001, S110
            pass
        # Unknown, said plainly. This used to return "0.8.0", which is the worst
        # available guess on a corpus that is 142/143 Solidity 0.4.x: it makes
        # `solc_gte_0_8_0` hold and `solc_lt_0_8_0` fail, so a legacy contract would be
        # offered `gas.unchecked_increment` -- meaningless before 0.8 -- and denied
        # `vuln.explicit_overflow_check`, the only repair its whole class has. The
        # version is also written onto every `Instance`, where ESS weights it double on
        # a match, so a fabricated one quietly biases the evidence it is meant to index.
        #
        # Latent rather than live: on this toolchain the first branch resolves 0.4.26 for
        # legacy contracts and 0.8.35 for modern ones, so no committed measurement was
        # taken under the fallback. `_solc_range` treats "" as unsatisfiable, which
        # excludes the version-gated patterns and names them in the exclusion reasons
        # instead of choosing the wrong side of the boundary in silence.
        return ""

    # ---- struct packing -----------------------------------------------------------
    @staticmethod
    def _packable_structs(contract) -> list[str]:
        """Structs whose slot count would drop under reordering/narrowing."""
        out = []
        for st in getattr(contract, "structures", []):
            widths: list[int] = []
            for elem in st.elems_ordered:
                w = type_width_bits(elem.type)
                if w is None:
                    widths = []
                    break
                widths.append(w)
            if len(widths) >= 2 and _slots_optimal(widths) < _slots_sequential(widths) or len(widths) >= 2 and sum(widths) <= 256 and _slots_sequential(widths) > 1:
                out.append(st.name)
        return out

    @staticmethod
    def _parallel_bool_mappings(contract) -> int:
        """Count of mapping(K => bool) state variables sharing a key type."""
        by_key: Counter = Counter()
        for var in contract.state_variables:
            t = var.type
            if (MappingType is not None and isinstance(t, MappingType)
                    and str(t.type_to) == "bool"):
                by_key[str(t.type_from)] += 1
        return max(by_key.values()) if by_key else 0

    @staticmethod
    def _ctor_only_state_vars(contract) -> set[str]:
        """State variables written in the constructor and nowhere else."""
        written_elsewhere: set[str] = set()
        written_in_ctor: set[str] = set()
        for fn in contract.functions:
            target = written_in_ctor if fn.is_constructor else written_elsewhere
            target |= {v.name for v in fn.state_variables_written if v is not None}
        return written_in_ctor - written_elsewhere

    # ---- security properties -------------------------------------------------------
    @staticmethod
    def _holds(fn, fn_checks: dict[str, set[str]], fired: set[str]) -> set[str]:
        """A property holds when none of its witness detectors fired on this function.

        Loaded from patterns/security_properties.json so the mapping lives in one place.
        """
        from .patterns import load_security_properties

        mine = fn_checks.get(fn.full_name, set()) | fn_checks.get(fn.name, set())
        holds = set()
        for prop in load_security_properties():
            if not (set(prop.witness_detectors) & mine):
                holds.add(prop.id)
        return holds

    # ---- the IR walk ----------------------------------------------------------------
    def _function_facts(self, contract, fn, key: str, solc: str, *,
                        packable: list[str], n_bool_maps: int,
                        ctor_only: set[str]) -> FunctionFacts:
        nodes = list(fn.nodes)

        n_ext = count_external_calls(fn)

        has_loop = any(n.type in (NodeType.STARTLOOP, NodeType.IFLOOP) for n in nodes)
        bounded = self._bounded_loop_counter(nodes)

        # repeated reads of the same state variable
        reads: Counter = Counter()
        for n in nodes:
            for v in n.state_variables_read:
                if v is not None:
                    reads[v.name] += 1

        revert_strings = self._count_revert_strings(nodes)

        readonly_params = self._readonly_reference_params(fn)
        touches_sender = self._checks_msg_sender(nodes)
        # A `delegatecall` writes whatever the callee's code writes, into this contract's
        # storage; `Proxy.forward` writes nothing directly and can overwrite the owner.
        mutates_state = bool(fn.state_variables_written) or any(
            ".delegatecall" in str(getattr(n, "expression", "") or "") for n in nodes)
        externally_callable = fn.visibility in ("public", "external")
        unprotected = (
            externally_callable and mutates_state
            and not fn.modifiers and not touches_sender
            and self._privileged_effect(fn)
        )

        co_accessed = self._co_accessed_structs(fn, packable)

        return FunctionFacts(
            fid=key,
            signature=fn.full_name,
            visibility=fn.visibility,
            solc_version=solc,
            is_payable=bool(fn.payable),
            modifiers=[m.name for m in fn.modifiers],
            n_external_calls=n_ext,
            has_loop=has_loop,
            bounded_loop_counter=bounded,
            loop_rereads_length=False,                # set from the cache-array-length detector
            readonly_ref_params=readonly_params,
            repeated_state_reads={k: v for k, v in reads.items() if v >= 2},
            state_write_after_call=False,             # set from the reentrancy detectors
            unchecked_lowlevel=False,                 # set from the unchecked-* detectors
            timestamp_in_branch=False,                # set from timestamp / weak-prng
            stale_blockhash=self._stale_blockhash(fn),
            uninitialised_pointer=self._uninitialised_pointer(fn),
            blocking_payment=self._blocking_payment(fn),
            revert_string_count=revert_strings,
            unguarded_initializer=self._is_unguarded_initializer(fn, unprotected),
            unprotected_mutation=unprotected,
            packable_structs=list(packable),
            co_accessed_structs=co_accessed,
            parallel_bool_mappings=n_bool_maps,
            statevars_written_only_in_ctor=sorted(ctor_only),
            holds_properties=set(),
            manifest_flags=set(self.manifest_flags),
        )

    # ---- individual predicates -------------------------------------------------------
    #: require/revert forms that embed a string literal in bytecode.
    _REVERT_WITH_STRING = re.compile(
        r"\b(require\(bool,string\)|revert\(string\)|assert\(bool,string\))"
    )

    @classmethod
    def _count_revert_strings(cls, nodes) -> int:
        """Count require/revert calls carrying a string reason.

        `node.solidity_calls` yields IR *operations*, not SolidityFunction objects, and
        their repr differs across Slither releases. The node expression renders the
        resolved signature (`require(bool,string)(cond, "msg")`) consistently, so match
        on that and fall back to the IR text.
        """
        total = 0
        for n in nodes:
            text = str(n.expression) if n.expression is not None else ""
            hits = len(cls._REVERT_WITH_STRING.findall(text))
            if not hits:
                hits = sum(
                    1 for sc in n.solidity_calls
                    if cls._REVERT_WITH_STRING.search(str(sc))
                )
            total += hits
        return total

    @staticmethod
    def _bounded_loop_counter(nodes) -> bool:
        """A loop counter is bounded when the guard compares it to an array length or a
        literal/constant. Deliberately conservative: an attacker-influenced bound must not
        qualify, because `unchecked{++i}` is only sound when overflow is impossible.
        """
        for n in nodes:
            if n.type is not NodeType.IFLOOP or n.expression is None:
                continue
            expr = str(n.expression)
            if ".length" in expr:
                return True
            if re.search(r"[<>]=?\s*\d+\s*$", expr):
                return True
        return False

    @staticmethod
    def _readonly_reference_params(fn) -> list[str]:
        """Memory reference-type params never written -> calldata candidates."""
        written = {v.name for v in fn.variables_written if v is not None}
        out = []
        for p in fn.parameters:
            location = getattr(p, "location", None)
            if location != "memory":
                continue
            t = p.type
            is_reference = (
                (ArrayType is not None and isinstance(t, ArrayType))
                or str(t) in ("bytes", "string")
                or (UserDefinedType is not None and isinstance(t, UserDefinedType))
            )
            if is_reference and p.name not in written:
                out.append(p.name)
        return out

    @staticmethod
    def _checks_msg_sender(nodes) -> bool:
        """Whether `msg.sender` is used to *gate* execution, not merely mentioned.

        Any read used to count as protection, which is wrong in the one case that
        matters most: `owner = msg.sender` in a public function reads `msg.sender` and
        is the vulnerability rather than a defence against it. SmartBugs'
        `incorrect_constructor_name1` is exactly that -- a mistyped constructor anyone
        may call to seize the contract -- and the read made `unprotected_mutation` false,
        so `vuln.access_control_modifier` was never proposed for it. The whole
        access-control class verified at 0% because the repair was never planned, and
        the adversarial actor chosen for the plan that *was* produced could not
        demonstrate an access-control bug.

        A guard is a read inside a condition: an `if`, or a `require`/`assert`
        argument. An assignment is not a guard.
        """
        for n in nodes:
            names = {getattr(v, "name", "") for v in n.solidity_variables_read}
            if "msg.sender" not in names:
                continue
            if n.contains_if() or n.contains_require_or_assert():
                return True
            # A `return msg.sender == owner;` in a helper also gates, via its caller.
            if n.type == NodeType.RETURN:
                return True
        return False

    @staticmethod
    def _privileged_effect(fn) -> bool:
        """Whether the function does something only a privileged caller should do.

        `unprotected_mutation` used to be any public state write without a guard, which
        is every `deposit()` and `withdraw()` -- functions every user is meant to call --
        and `vuln.access_control_modifier` was proposed on all of them. The ordinary-user
        probe refuses the resulting lock-outs, but each one cost a full round. The
        predicate is now the static counterpart of the probe's own licence, which accepts
        a refusal only where serving the call destroyed the contract, emptied it, paid
        out more than was put in, or handed the caller a role:

          * it writes an address-typed state variable (a role: `owner`, `admin`, ...)
            or an `address => bool` registry (`isMinter[a] = true`);
          * it can `selfdestruct` / `suicide`;
          * it sends the contract's whole balance;
          * it sends ether to an address the caller chose (a parameter);
          * it `delegatecall`s an address the caller chose -- running arbitrary code with
            this contract's storage, which is `Proxy.forward`'s whole vulnerability;
          * it writes someone else's entry in an `address => address` map
            (`owners[_new] = msg.sender`, MultiOwnable's grant). A caller writing their
            *own* entry (`referrer[msg.sender] = r`) is ordinary and does not count.

        Detector-backed findings (arbitrary-send-eth, suicidal, unprotected-upgrade) set
        the flag independently of this, as before.
        """
        # An address variable is a role only if something authorises against it:
        # `require(msg.sender == owner)`, a modifier, `tx.origin == owner`. `owner` in
        # `onlyOwner` is one; `currentFrontrunner` in an auction is never compared with a
        # caller, and treating its write as taking a role put an owner check on `bid()`
        # -- every bidder but the deployer locked out of a public auction.
        contract_text = getattr(getattr(getattr(fn, "contract", None), "source_mapping",
                                        None), "content", "") or ""

        def authorises(name: str) -> bool:
            n = re.escape(name)
            return bool(re.search(
                rf"(?:msg\.sender|tx\.origin)\s*[!=]=\s*{n}\b"
                rf"|\b{n}\s*[!=]=\s*(?:msg\.sender|tx\.origin)", contract_text))

        for v in fn.state_variables_written:
            t = getattr(v, "type", None)
            if (isinstance(t, ElementaryType) and str(t).startswith("address")
                    and (authorises(v.name) or not contract_text)):
                return True
            # A role registry: `mapping(address => bool) isMinter`. Granting an entry is
            # granting a role. A balance mapping (`address => uint`) is not one -- every
            # depositor writes their own entry.
            if (isinstance(t, MappingType) and str(t.type_from).startswith("address")
                    and str(t.type_to) == "bool"):
                return True
        called = {getattr(c, "name", str(c)) for c in getattr(fn, "solidity_calls", [])}
        if any(n.startswith(("selfdestruct", "suicide")) for n in called):
            return True
        params = {p.name for p in fn.parameters if p.name}
        exprs = [str(getattr(n, "expression", "") or "") for n in fn.nodes]
        for v in fn.state_variables_written:
            t = getattr(v, "type", None)
            if (params and isinstance(t, MappingType)
                    and str(t.type_from).startswith("address")
                    and str(t.type_to).startswith("address")):
                keyed = rf"\b{re.escape(v.name)}\s*\[\s*(?:{'|'.join(map(re.escape, params))})\s*\]\s*=(?!=)"
                if any(re.search(keyed, e) for e in exprs):
                    return True
        for e in exprs:
            m = re.match(r"\s*(?:\(.*?\)\s*=\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*\.delegatecall\b", e)
            if m is None:
                m = re.search(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\.delegatecall\b", e)
            if m and m.group(1) in params:
                return True
        for n in fn.nodes:
            expr = str(getattr(n, "expression", "") or "")
            if not re.search(r"\.(transfer|send)\(|\.call\.value\(|\.call\{value", expr):
                continue
            if re.search(r"\bthis\.balance\b|address\(this\)\.balance", expr):
                return True
            recipient = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*\.", expr)
            if recipient and recipient.group(1) in params:
                return True
        return False

    @staticmethod
    def _uninitialised_pointer(fn) -> bool:
        """Whether a local struct or array is a storage pointer with nothing to point at.

        All three of SmartBugs' `other` contracts are this. `NameRecord newRecord;` in
        `name_registrar` points at slot 0, so `newRecord.name = _name` writes the
        `unlocked` flag the function then checks: the caller sets its own permission.
        """
        return any(getattr(v, "is_storage", False) and not getattr(v, "initialized", True)
                   for v in getattr(fn, "local_variables", []) or [])

    @staticmethod
    def _stale_blockhash(fn) -> bool:
        """Whether the function reads `blockhash(n)` for an `n` that can be out of window.

        The EVM answers `blockhash(n)` only for the 256 most recent blocks and returns zero
        for anything older -- and for the current block. A contract that stores a block
        number and reads its hash later (`PredictTheBlockHashChallenge.settle`) pays anyone
        who guessed zero and waited 257 blocks. Only `blockhash(block.number - k)` with a
        constant 1 <= k <= 256 is always in range; every other argument -- a stored number,
        a parameter, arithmetic on either -- is counted. Read from the source, because no
        Slither detector names this.
        """
        sm = getattr(fn, "source_mapping", None)
        text = getattr(sm, "content", "") or ""
        for m in re.finditer(r"(?:block\.)?blockhash\s*\(", text):
            depth, i = 1, m.end()
            while i < len(text) and depth:
                depth += {"(": 1, ")": -1}.get(text[i], 0)
                i += 1
            arg = text[m.end():i - 1].strip()
            k = re.fullmatch(r"block\.number\s*-\s*(\d+)", arg)
            if k and 1 <= int(k.group(1)) <= 256:
                continue
            return True
        return False

    # A payment whose failure reverts: `R.transfer(v)` (one argument -- an ERC-20
    # `transfer(to, amount)` has two), `require(R.send(v))`, `if (!R.send(v)) throw`.
    _BLOCKING = re.compile(
        r"require\s*\(\s*(?P<a>[\w\.\[\]]+?)\.send\s*\([^,()]*\)\s*\)"
        r"|(?P<b>[\w\.\[\]]+?)\.transfer\s*\([^,()]*\)"
        r"|if\s*\(\s*!\s*(?P<c>[\w\.\[\]]+?)\.send\s*\([^,()]*\)\s*\)\s*throw")

    @staticmethod
    def _blocking_payment(fn) -> bool:
        """A payment that can block the function, to a payee an attacker can become.

        `require(currentFrontrunner.send(currentBid))`: a frontrunner whose contract refuses
        the refund makes every later bid revert, and the auction is frozen with them on
        top. Two payees qualify, because an attacker can occupy them: the holder the caller
        replaces in the same function (`currentFrontrunner = msg.sender`), and an indexed
        payee inside a loop (`refundAddresses[x]`), where one refusal stops everyone after
        it. A payment to the caller itself only hurts the caller, and one to the owner has
        no attacker in the payee's seat.
        """
        sm = getattr(fn, "source_mapping", None)
        text = getattr(sm, "content", "") or ""
        loops = [m.start() for m in re.finditer(r"\b(?:for|while)\s*\(", text)]
        for m in FactExtractor._BLOCKING.finditer(text):
            payee = (m.group("a") or m.group("b") or m.group("c")).strip()
            if payee in ("msg.sender", "this", "tx.origin"):
                continue
            replaced = re.search(rf"\b{re.escape(payee)}\s*=\s*msg\.sender\b", text)
            in_loop = "[" in payee and any(p < m.start() for p in loops)
            if replaced or in_loop:
                return True
        return False

    @staticmethod
    def _is_unguarded_initializer(fn, unprotected: bool) -> bool:
        if not unprotected:
            return False
        return bool(re.match(r"^(init|initialize|setup|__init)", fn.name, re.IGNORECASE))

    @staticmethod
    def _co_accessed_structs(fn, packable: list[str]) -> list[str]:
        """Packable structs whose fields this function touches together.

        Packing only pays off when the packed fields share a transaction; if they are read
        on separate calls the masking overhead can make runtime gas worse. Approximated
        here by "this function touches the struct at all"; a field-level refinement is
        listed as future work.
        """
        out = []
        for n in fn.nodes:
            expr = str(n.expression) if n.expression is not None else ""
            for name in packable:
                if name in expr and name not in out:
                    out.append(name)
        for v in list(fn.state_variables_read) + list(fn.state_variables_written):
            t = str(getattr(v, "type", ""))
            for name in packable:
                if name in t and name not in out:
                    out.append(name)
        return out


def extract_facts(target: str | Path, solc_version: str | None = None,
                  manifest_flags: Iterable[str] = ()) -> ExtractionResult:
    """Convenience wrapper."""
    return FactExtractor(target, solc_version, manifest_flags).extract()
