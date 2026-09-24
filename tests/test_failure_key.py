"""Which precondition a contextual-blacklist failure is keyed on, and what that implies.

Two schemes (`CONFIG.loop.failure_key`). The original, "first_active", keys on the
alphabetically first active precondition -- it describes the *function*, so each
pattern's failures land in one of a couple of buckets by function shape. "requires" was
proposed as the fix and briefly made the default; it keys on the pattern's own
requirement, and stage S1 guarantees every requirement is active for every candidate, so
it is **one key per pattern**: a global blacklist by construction. Both are tested here,
the second including that property, because it is the finding rather than a detail.

Two invariants hold under either scheme, because the obvious implementation breaks each:

* **The reader and the writer use one key.** The retriever records it on
  `RetrievalResult.failure_keys` and both writers read it back.
* **One failure is still one edge.** `failure_penalty` sums over edges, so a key of two
  preconditions would double-charge every failure.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from solsmith.config import CONFIG
from solsmith.eval.ablation import get as get_ablation
from solsmith.kg.patterns import load_patterns, load_preconditions
from solsmith.kg.store import failure_context
from solsmith.optimise import _failure_key, _record_failure, _record_success
from solsmith.retrieval.constraints import FunctionFacts
from solsmith.retrieval.retriever import ConstrainedRetriever

CACHE = "gas.storage_to_memory_cache"
CEI = "vuln.cei_reorder"


# ------------------------------------------------------------------ the key itself

def test_the_two_schemes_pick_different_preconditions():
    active = {"has_external_call", "repeated_state_read", "write_after_external_call"}
    # Alphabetically first active is `has_external_call` -- the old key for every pattern.
    assert failure_context(active) == ["has_external_call"]
    assert failure_context(active, requires=["repeated_state_read"]) == [
        "repeated_state_read"]
    assert failure_context(active, requires=["write_after_external_call"]) == [
        "write_after_external_call"]


def test_under_requires_two_patterns_on_one_function_get_different_keys():
    """True, and it was the argument for the scheme -- but it varies the key *across*
    patterns. What a contextual blacklist needs is variation *within* one pattern across
    the functions it applies to, and there the requirement key is constant; see
    `test_the_requires_key_is_one_constant_per_pattern`."""
    active = {"has_external_call", "repeated_state_read", "write_after_external_call"}
    cache = failure_context(active, requires=["repeated_state_read"])
    cei = failure_context(active, requires=["write_after_external_call"])
    assert cache != cei


def test_a_failure_still_costs_exactly_one_edge():
    active = {"a", "b", "c"}
    assert len(failure_context(active, requires=["b", "c"])) == 1
    assert len(failure_context(active, requires=[])) == 1


def test_a_pattern_requiring_nothing_active_falls_back_rather_than_recording_nothing():
    """`no_constraints` lets a pattern through with its requirements unmet. Returning an
    empty key there would make its failures unrecordable -- a silent no-op on exactly the
    ablation that exists to observe what the constraints prevent."""
    assert failure_context({"x", "y"}, requires=["z"]) == ["x"]
    assert failure_context(set(), requires=["z"]) == []


# ------------------------------------------------------------------ the retriever records it

def _facts() -> FunctionFacts:
    f = FunctionFacts("C.f()", "C.f()", "public", "0.4.26")
    f.repeated_state_reads = {"total": 3}
    f.n_external_calls = 1
    f.state_write_after_call = True
    return f


@pytest.fixture
def scheme():
    """Set CONFIG.loop.failure_key for one test and put it back."""
    loop = CONFIG.loop
    original = loop.failure_key

    def _set(name: str) -> None:
        object.__setattr__(loop, "failure_key", name)

    yield _set
    object.__setattr__(loop, "failure_key", original)


def _retrieve():
    return ConstrainedRetriever(None, load_patterns(), load_preconditions()).retrieve(
        _facts(), top_k=16)


def test_the_default_key_is_the_first_active_precondition_for_every_pattern():
    res = _retrieve()
    first = sorted(res.active_preconditions)[:1]
    assert res.candidates
    assert all(res.failure_keys[c.pattern.id] == first for c in res.candidates)


def test_the_requires_key_is_one_constant_per_pattern(scheme):
    """The property that makes it a global blacklist. S1 admits a candidate only when all
    its requirements are active, so the key never depends on the function: the same
    pattern gets the same key on two functions that share nothing else."""
    scheme("requires")
    patterns = {p.id: p for p in load_patterns()}
    res = _retrieve()
    for c in res.candidates:
        req = patterns[c.pattern.id].requires
        if req:
            assert res.failure_keys[c.pattern.id] == sorted(req)[:1]
    for p in patterns.values():
        if not p.requires:
            continue
        a = failure_context(set(p.requires) | {"has_external_call"}, p.requires)
        b = failure_context(set(p.requires) | {"no_external_call", "solc_lt_0_8_0"},
                            p.requires)
        assert a == b, f"{p.id}: the requirement key varied with the function"


def test_an_unknown_scheme_is_refused_rather_than_silently_defaulted(scheme):
    scheme("per_pattern_magic")
    with pytest.raises(ValueError, match="SOLSMITH_FAILURE_KEY"):
        _retrieve()


def test_the_contract_scoped_path_records_keys_too():
    """The second retrieval path. Missing it is the shape of defect `_apply_blacklist`
    was already extracted once to prevent."""
    retr = ConstrainedRetriever(None, load_patterns(), load_preconditions())
    res = retr.retrieve_contract({"C.f()": _facts()})
    for c in res.candidates:
        assert c.pattern.id in res.failure_keys


# ------------------------------------------------------------------ writers read it back

class _Recorder:
    def __init__(self):
        self.failures: list[tuple[str, str]] = []
        self.successes: list[tuple[str, str]] = []

    def record_failure(self, pid, cid, reason):
        self.failures.append((pid, cid))

    def record_success(self, pid, cid):
        self.successes.append((pid, cid))


def test_the_writer_writes_the_edge_the_reader_reads():
    res = ConstrainedRetriever(None, load_patterns(), load_preconditions()).retrieve(
        _facts(), top_k=16)
    planned = [c.pattern.id for c in res.candidates][:2]
    store = _Recorder()
    _record_failure(store, get_ablation("full"), planned, res, "equivalence: refuted")
    assert store.failures == [(pid, res.failure_keys[pid][0]) for pid in planned]

    _record_success(store, get_ablation("full"), planned, res)
    assert store.successes == store.failures, "success must clear the edge failure wrote"


def test_no_current_path_takes_the_unscoped_fallback():
    res = ConstrainedRetriever(None, load_patterns(), load_preconditions()).retrieve(
        _facts(), top_k=16)
    for c in res.candidates:
        assert _failure_key(res, c.pattern.id) == res.failure_keys[c.pattern.id]


def test_a_result_without_keys_still_records_on_the_old_key():
    """A retrieval result built by hand -- as the dual loop's tests do -- has no keys."""
    bare = SimpleNamespace(active_preconditions={"b", "a"})
    assert _failure_key(bare, CEI) == ["a"]
