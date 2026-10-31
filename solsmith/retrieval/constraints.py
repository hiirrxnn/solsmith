"""Precondition evaluators.

Each `Precondition.evaluator` names a function here. They read the Slither-derived
`FunctionFacts` record rather than re-parsing, so a whole pattern library can be
filtered against a function in microseconds.

This module is what replaces GasAgent's cosine-similarity-above-0.7 retrieval: a
pattern is a *candidate* only if every one of its preconditions evaluates true.
Embedding similarity is demoted to a tie-break inside the ranker.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

REGISTRY: dict[str, Callable[[FunctionFacts, dict], bool]] = {}


def evaluator(name: str):
    def deco(fn):
        REGISTRY[name] = fn
        return fn
    return deco


@dataclass
class FunctionFacts:
    """Everything a precondition may need, pre-computed once per function."""
    fid: str
    signature: str
    visibility: str
    solc_version: str
    is_payable: bool = False
    modifiers: list[str] = field(default_factory=list)
    n_external_calls: int = 0
    has_loop: bool = False
    bounded_loop_counter: bool = False
    loop_rereads_length: bool = False
    readonly_ref_params: list[str] = field(default_factory=list)
    repeated_state_reads: dict[str, int] = field(default_factory=dict)
    state_write_after_call: bool = False
    unchecked_lowlevel: bool = False
    timestamp_in_branch: bool = False
    # `blockhash(n)` on an `n` that can be more than 256 blocks back (or the current block),
    # where the EVM returns zero rather than a hash.
    stale_blockhash: bool = False
    uninitialised_pointer: bool = False
    # A payment to someone other than the caller whose failure reverts the function, to a
    # payee an attacker can become: the holder the caller replaces, or one of a loop's.
    blocking_payment: bool = False
    revert_string_count: int = 0
    unguarded_initializer: bool = False
    unprotected_mutation: bool = False
    packable_structs: list[str] = field(default_factory=list)
    co_accessed_structs: list[str] = field(default_factory=list)
    parallel_bool_mappings: int = 0
    statevars_written_only_in_ctor: list[str] = field(default_factory=list)
    holds_properties: set[str] = field(default_factory=set)
    manifest_flags: set[str] = field(default_factory=set)


def _ver_tuple(v: str) -> tuple[int, ...]:
    """Parse a version, or return () for one that cannot be read.

    `int("")` raises, and this is called on `FunctionFacts.solc_version`, which is
    whatever version detection managed to resolve. A ValueError here would abort
    retrieval for the whole function rather than excluding one precondition.
    """
    parts = v.split("+")[0].split("-")[0].split(".")[:3]
    try:
        return tuple(int(x) for x in parts)
    except ValueError:
        return ()


@evaluator("solc_version_range")
def _solc_range(f: FunctionFacts, p: dict) -> bool:
    """An unknown compiler version satisfies no version range.

    Both directions matter and they are not symmetric in consequence. Guessing high
    enables `gas.unchecked_increment` on a compiler with no built-in overflow checks;
    guessing low proposes an overflow guard the compiler already inserts. Refusing to
    guess excludes both and says so in the exclusion reasons, which is the difference
    between a visible gap and a wrong patch.
    """
    v = _ver_tuple(f.solc_version)
    if not v:
        return False
    if "min" in p and v < _ver_tuple(p["min"]):
        return False
    if "max" in p and v >= _ver_tuple(p["max"]):
        return False
    return True


@evaluator("bounded_loop_counter")
def _bounded_loop(f: FunctionFacts, p: dict) -> bool:
    return f.has_loop and f.bounded_loop_counter


@evaluator("loop_rereads_length")
def _loop_len(f: FunctionFacts, p: dict) -> bool:
    return f.loop_rereads_length


@evaluator("visibility_is")
def _visibility(f: FunctionFacts, p: dict) -> bool:
    return f.visibility == p.get("visibility")


@evaluator("param_readonly")
def _param_readonly(f: FunctionFacts, p: dict) -> bool:
    return bool(f.readonly_ref_params)


@evaluator("external_call_count")
def _ext_calls(f: FunctionFacts, p: dict) -> bool:
    n = f.n_external_calls
    return n >= p.get("min", 0) and n <= p.get("max", 1 << 30)


@evaluator("repeated_state_read")
def _repeat_read(f: FunctionFacts, p: dict) -> bool:
    return any(c >= p.get("min", 2) for c in f.repeated_state_reads.values())


@evaluator("statevar_written_only_in_constructor")
def _write_once(f: FunctionFacts, p: dict) -> bool:
    return bool(f.statevars_written_only_in_ctor)


@evaluator("struct_packable")
def _struct_packable(f: FunctionFacts, p: dict) -> bool:
    return bool(f.packable_structs)


@evaluator("struct_fields_co_accessed")
def _struct_co(f: FunctionFacts, p: dict) -> bool:
    return bool(set(f.packable_structs) & set(f.co_accessed_structs))


@evaluator("parallel_bool_mappings")
def _bool_maps(f: FunctionFacts, p: dict) -> bool:
    return f.parallel_bool_mappings >= p.get("min", 2)


@evaluator("state_write_after_call")
def _cei_violation(f: FunctionFacts, p: dict) -> bool:
    return f.state_write_after_call


@evaluator("unprotected_mutation")
def _unprotected(f: FunctionFacts, p: dict) -> bool:
    return f.unprotected_mutation


@evaluator("unchecked_lowlevel")
def _unchecked_ll(f: FunctionFacts, p: dict) -> bool:
    return f.unchecked_lowlevel


@evaluator("timestamp_dependence")
def _timestamp(f: FunctionFacts, p: dict) -> bool:
    return f.timestamp_in_branch


@evaluator("uninitialised_pointer")
def _uninitialised_pointer(f: FunctionFacts, p: dict) -> bool:
    return f.uninitialised_pointer


@evaluator("stale_blockhash")
def _stale_blockhash(f: FunctionFacts, p: dict) -> bool:
    return f.stale_blockhash


@evaluator("blocking_payment")
def _blocking_payment(f: FunctionFacts, p: dict) -> bool:
    return f.blocking_payment


@evaluator("revert_string_count")
def _revert_strings(f: FunctionFacts, p: dict) -> bool:
    return f.revert_string_count >= p.get("min", 1)


@evaluator("unguarded_initializer")
def _init_guard(f: FunctionFacts, p: dict) -> bool:
    return f.unguarded_initializer


@evaluator("manifest_flag")
def _manifest(f: FunctionFacts, p: dict) -> bool:
    return p.get("flag") in f.manifest_flags


def evaluate(precondition_id: str, evaluator_name: str, params: dict,
             facts: FunctionFacts) -> bool:
    fn = REGISTRY.get(evaluator_name)
    if fn is None:
        raise KeyError(f"no evaluator registered for '{evaluator_name}' "
                       f"(precondition {precondition_id})")
    return fn(facts, params or {})


def active_preconditions(preconds, facts: FunctionFacts) -> set[str]:
    """Ids of every precondition currently true for this function.

    Doubles as the context key for contextual negative feedback (GraphStore.record_failure).
    """
    out = set()
    for c in preconds:
        # Deliberately not caught. An unregistered evaluator used to be swallowed here
        # and the precondition simply left out of the set, which turns "this cannot be
        # evaluated" into "this is false" -- and both readers of that set take real
        # damage from the substitution. S1 stops filtering, so a pattern is offered on a
        # function that cannot host it; and `active_preconditions` is the *context key*
        # for `record_failure`, so the contextual blacklist attaches failures to the
        # wrong context and penalises the pattern where it was never tried.
        #
        # `validate()` now refuses a precondition whose evaluator is not registered, so
        # this should be unreachable; it stays as the backstop for a library loaded
        # without validation, and a loud stop beats a filter that quietly stopped
        # filtering.
        if evaluate(c.id, c.evaluator, c.params, facts):
            out.add(c.id)
    return out
