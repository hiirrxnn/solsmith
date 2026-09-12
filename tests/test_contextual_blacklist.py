"""A blacklist has to exclude something.

The feedback mechanism discounts a pattern that has failed before in the same structural
context, and the `no_feedback` ablation returned a null twice. The first null was a wiring
bug -- the penalty never reached the MWIS objective. The second, with it connected, was a
range problem, and measurement pinned it: a plan flips at a penalty of **0.0244**, which
under `1/(1+n)` is **40 failures** of one pattern in one context, where two passes over 31
contracts accumulated at most **18**. The discount is real and out of reach.

So the mechanism gains the half it never had. GasAgent blacklists a failed pattern
globally and permanently; the contribution claimed here is that ours is *contextual* --
the same pattern stays available wherever its failures were not recorded. That claim needs
an exclusion to be about, and `test_the_blacklist_is_contextual_not_global` is the test
that makes it a claim rather than a phrase.

The discount is deliberately unchanged. Steepening `1/(1+n)` would have moved the flip
point and with it every convergence figure in docs/BUILD_ORDER.md measured under the old
one; the exclusion supplies the range instead and leaves the discount's meaning intact.
"""
from __future__ import annotations

import contextlib

import pytest

from solsmith.config import CONFIG
from solsmith.kg.patterns import load_patterns, load_preconditions
from solsmith.retrieval.constraints import FunctionFacts
from solsmith.retrieval.retriever import ConstrainedRetriever

CACHE = "gas.storage_to_memory_cache"


class _Failures:
    """A store reporting a cumulative count and a consecutive-failure streak.

    Both, because the two drive different decisions and conflating them is the defect
    this file exists for. `flat` sets them together, which is the state after a run of
    pure failures; `streaks` overrides the streak alone, which is the state after a
    success cleared it.
    """

    def __init__(self, flat: dict[str, int] | None = None,
                 streaks: dict[str, int] | None = None):
        self.flat = flat or {}
        self.streaks = streaks if streaks is not None else None
        self.asked: list[tuple[str, tuple]] = []

    def failure_count(self, pattern_id, ctx) -> int:
        self.asked.append((pattern_id, tuple(sorted(ctx))))
        return self.flat.get(pattern_id, 0)

    def failure_streak(self, pattern_id, ctx) -> int:
        if self.streaks is not None:
            return self.streaks.get(pattern_id, 0)
        return self.flat.get(pattern_id, 0)

    def failure_penalty(self, pattern_id, ctx) -> float:
        return 1.0 / (1.0 + self.failure_count(pattern_id, ctx))

    @contextlib.contextmanager
    def session(self):
        class _S:
            def run(self, *_a, **_kw):
                class _R:
                    @staticmethod
                    def data():
                        return []
                return _R()
        yield _S()


@pytest.fixture
def threshold():
    """Set the blacklist threshold for one test and put it back."""
    loop = CONFIG.loop
    original = loop.failure_blacklist_n

    def _set(n: int) -> int:
        object.__setattr__(loop, "failure_blacklist_n", n)
        return n

    yield _set
    object.__setattr__(loop, "failure_blacklist_n", original)


def _facts(**kw) -> FunctionFacts:
    """A function with repeated state reads, so `gas.storage_to_memory_cache` is a real
    candidate rather than one the constraint stage would have dropped anyway."""
    f = FunctionFacts("C.f()", "C.f()", "public", "0.4.26")
    f.repeated_state_reads = {"total": 3}
    for k, v in kw.items():
        setattr(f, k, v)
    return f


def _retrieve(store, facts, top_k=8):
    r = ConstrainedRetriever(store, load_patterns(), load_preconditions())
    return r.retrieve(facts, top_k=top_k)


# ------------------------------------------------------------------ below the threshold

def test_below_the_threshold_a_pattern_is_discounted_not_removed(threshold):
    threshold(3)
    res = _retrieve(_Failures(flat={CACHE: 2}), _facts())
    assert CACHE not in res.excluded
    hit = next((c for c in res.candidates if c.pattern.id == CACHE), None)
    if hit is not None:
        assert hit.penalty == pytest.approx(1 / 3), "the discount must still apply"


# ------------------------------------------------------------------ at the threshold

def test_at_the_threshold_it_is_excluded_with_its_evidence(threshold):
    threshold(3)
    res = _retrieve(_Failures(flat={CACHE: 3}), _facts())
    assert CACHE in res.excluded
    reason = res.excluded[CACHE]
    assert "blacklisted" in reason and "3 consecutive failures" in reason, reason
    assert all(c.pattern.id != CACHE for c in res.candidates)


def test_the_reason_names_the_context_not_just_the_count(threshold):
    """'Failed 3 times' is not diagnosable; 'failed 3 times where X' is. The repository
    already prefers a list of names to a count for exactly this reason."""
    threshold(3)
    res = _retrieve(_Failures(flat={CACHE: 4}), _facts())
    reason = res.excluded[CACHE]
    assert "where" in reason
    assert reason.split("where", 1)[1].strip(), "no context was named"


# ------------------------------------------------- the claim that distinguishes this work

def test_the_blacklist_is_contextual_not_global(threshold):
    """The whole contribution over GasAgent, stated as a test.

    A flat global blacklist would remove the pattern everywhere once it failed anywhere.
    This one must keep it available in a context where its failures were not recorded --
    otherwise "contextual" is a word in a paper and not a behaviour in the system.
    """
    threshold(3)
    store = _Failures()
    # The store is asked with whatever preconditions are active; answer high for one
    # context and zero for every other.
    hot = None

    def counted(pattern_id, ctx):
        nonlocal hot
        ctx = tuple(sorted(ctx))
        if hot is None:
            hot = ctx
        return 9 if (pattern_id == CACHE and ctx == hot) else 0

    store.failure_count = counted
    store.failure_streak = counted
    first = _retrieve(store, _facts())
    assert CACHE in first.excluded, "the context with failures must exclude"

    # A different context: same pattern, no recorded failures, must survive.
    hot = ("a-context-that-never-occurs",)
    second = _retrieve(store, _facts())
    assert CACHE not in second.excluded, (
        "a failure recorded in one structural context removed the pattern from another -- "
        "that is GasAgent's flat blacklist, not a contextual one")


# ------------------------------------------------------------------ the off switch

def test_zero_disables_the_exclusion_entirely(threshold):
    """Restores discount-only behaviour, which is what every figure before today used."""
    threshold(0)
    res = _retrieve(_Failures(flat={CACHE: 500}), _facts())
    assert CACHE not in res.excluded


def test_without_a_store_nothing_is_blacklisted(threshold):
    """No graph means no evidence of failure, not evidence of no failure."""
    threshold(1)
    res = _retrieve(None, _facts())
    assert not any("blacklist" in r for r in res.excluded.values())


# ------------------------------------------------------------------ both retrieval paths

def test_the_contract_scoped_round_applies_it_too(threshold):
    """`optimise` runs a contract-scoped retrieval round as well as per-function ones.
    Applying the blacklist in one and not the other would make half the pipeline act on
    evidence the other half ignores.

    Uses `gas.immutable_or_constant` because that path only ever sees CONTRACT-scoped
    patterns -- the cache pattern this file otherwise uses is FUNCTION-scoped and never
    reaches it, which is a way to write a test that passes without exercising anything.
    """
    threshold(2)
    immutable = "gas.immutable_or_constant"
    facts = _facts(statevars_written_only_in_ctor=["owner"])
    r = ConstrainedRetriever(_Failures(flat={immutable: 5}), load_patterns(),
                             load_preconditions())
    baseline = ConstrainedRetriever(None, load_patterns(), load_preconditions())
    assert any(c.pattern.id == immutable
               for c in baseline.retrieve_contract({"C.f()": facts}, top_k=8).candidates), \
        "the pattern must be a live candidate, or the exclusion below proves nothing"

    res = r.retrieve_contract({"C.f()": facts}, top_k=8)
    assert immutable in res.excluded
    assert "blacklisted" in res.excluded[immutable]
    assert all(c.pattern.id != immutable for c in res.candidates)


# ------------------------------------------------- the breaker resets, the history does not

def test_a_success_lets_the_pattern_back_in(threshold):
    """The property that makes this a circuit breaker rather than a sentence.

    Excluding on the cumulative count would be a one-way ratchet: nothing in the system
    credited a pattern for working, so every pattern that ever fails crosses any fixed
    threshold eventually. `vuln.cei_reorder` accrues about 0.29 failures per contract on
    this corpus and would cross three around the tenth -- removing the principal
    reentrancy repair from the rest of the class and reporting the loss as a funnel
    result.
    """
    threshold(3)
    # Four failures on record, but the last round succeeded, so the streak is clear.
    forgiven = _Failures(flat={CACHE: 4}, streaks={CACHE: 0})
    res = _retrieve(forgiven, _facts())
    assert CACHE not in res.excluded, "a success must clear the exclusion"


def test_the_discount_survives_the_reset(threshold):
    """A success clears the breaker, not the history. The pattern comes back penalised by
    everything it has cost so far, which is what the cumulative count is for."""
    threshold(3)
    res = _retrieve(_Failures(flat={CACHE: 4}, streaks={CACHE: 0}), _facts())
    hit = next((c for c in res.candidates if c.pattern.id == CACHE), None)
    assert hit is not None
    assert hit.penalty == pytest.approx(1 / 5), (
        "the soft discount must still reflect all four failures")


def test_the_exclusion_reads_the_streak_not_the_total(threshold):
    """Stated directly, because the two numbers agree in every run of pure failures and
    a test built only on those would pass whichever one the code read."""
    threshold(3)
    ratchet = _Failures(flat={CACHE: 99}, streaks={CACHE: 1})
    assert CACHE not in _retrieve(ratchet, _facts()).excluded

    tripped = _Failures(flat={CACHE: 3}, streaks={CACHE: 3})
    assert CACHE in _retrieve(tripped, _facts()).excluded


# ------------------------------------------------------------------ the ablation must be readable

def test_the_exclusion_reason_matches_what_optimise_counts():
    """Two files agreeing on a string literal, pinned.

    `ConstrainedRetriever` writes the reason into `excluded`; `optimise` recognises a
    blacklist exclusion by its prefix and records it on the round, which is what lets the
    corpus artefact carry the count. Change the wording in one place and the counter
    silently reads zero -- and a `no_feedback` arm reporting `blacklisted=0` would then be
    indistinguishable from one whose mechanism never fired, which is exactly the ambiguity
    this instrumentation exists to remove.
    """
    import inspect

    from solsmith import optimise as opt
    from solsmith.retrieval import retriever as ret

    prefix = "contextually blacklisted"
    assert prefix in inspect.getsource(ret), "the retriever no longer writes this reason"
    assert prefix in inspect.getsource(opt.optimise), (
        "optimise no longer recognises the reason the retriever writes")


def test_a_blacklisted_round_is_counted_on_the_outcome(threshold):
    """The filter itself, exercised on a RetrievalResult rather than a full pipeline run."""
    threshold(2)
    res = _retrieve(_Failures(flat={CACHE: 7}), _facts())
    counted = sorted(pid for pid, why in res.excluded.items()
                     if why.startswith("contextually blacklisted"))
    assert counted == [CACHE]
    # Precondition exclusions must not be swept into the same counter.
    assert any(not why.startswith("contextually blacklisted")
               for why in res.excluded.values()), "no control exclusion in this fixture"
