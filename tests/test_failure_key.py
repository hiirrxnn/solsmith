"""The contextual blacklist's key describes why a pattern applied, not the function.

`failure_context` used to return the alphabetically first *active* precondition for every
pattern. On the reentrancy class that took two values -- `has_external_call` and
`no_external_call` -- so a failure of `storage_to_memory_cache` and a failure of
`cei_reorder` on the same function landed on the same edge, and "contextual" degenerated
to "global" (docs/BUILD_ORDER.md section 7, points 4 and 7). The key is now the first
precondition the pattern `REQUIRES` that is active here.

Two further properties are pinned, because the obvious implementation breaks each:

* **The reader and the writer use one key.** The retriever records it on
  `RetrievalResult.failure_keys` and both writers read it back. Recomputing it in each
  writer is how three sites came to agree only by coincidence.
* **One failure is still one edge.** `failure_penalty` sums over edges, so a key of two
  preconditions would double-charge every failure.
"""
from __future__ import annotations

from types import SimpleNamespace

from solsmith.eval.ablation import get as get_ablation
from solsmith.kg.patterns import load_patterns, load_preconditions
from solsmith.kg.store import failure_context
from solsmith.optimise import _failure_key, _record_failure, _record_success
from solsmith.retrieval.constraints import FunctionFacts
from solsmith.retrieval.retriever import ConstrainedRetriever

CACHE = "gas.storage_to_memory_cache"
CEI = "vuln.cei_reorder"


# ------------------------------------------------------------------ the key itself

def test_the_key_is_the_required_precondition_not_the_first_active_one():
    active = {"has_external_call", "repeated_state_read", "write_after_external_call"}
    # Alphabetically first active is `has_external_call` -- the old key for every pattern.
    assert failure_context(active) == ["has_external_call"]
    assert failure_context(active, requires=["repeated_state_read"]) == [
        "repeated_state_read"]
    assert failure_context(active, requires=["write_after_external_call"]) == [
        "write_after_external_call"]


def test_two_patterns_on_one_function_no_longer_share_an_edge():
    """The property the old key lacked, and the reason it was changed."""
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


def test_every_candidate_carries_a_key_scoped_to_what_it_requires():
    patterns = {p.id: p for p in load_patterns()}
    res = ConstrainedRetriever(None, load_patterns(), load_preconditions()).retrieve(
        _facts(), top_k=16)
    assert res.candidates, "fixture should produce candidates"
    for c in res.candidates:
        key = res.failure_keys.get(c.pattern.id)
        assert key is not None, f"{c.pattern.id} has no key; its writer would fall back"
        scoped = set(patterns[c.pattern.id].requires) & res.active_preconditions
        if scoped:
            assert set(key) <= scoped, (c.pattern.id, key, scoped)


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
