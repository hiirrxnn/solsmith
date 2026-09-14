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

from solsmith.agents.patcher import DeterministicPatcher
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
        self.suppressed: dict[str, int] = {}

    def failure_count(self, pattern_id, ctx) -> int:
        self.asked.append((pattern_id, tuple(sorted(ctx))))
        return self.flat.get(pattern_id, 0)

    def failure_streak(self, pattern_id, ctx) -> int:
        if self.streaks is not None:
            return self.streaks.get(pattern_id, 0)
        return self.flat.get(pattern_id, 0)

    def failure_penalty(self, pattern_id, ctx) -> float:
        return 1.0 / (1.0 + self.failure_count(pattern_id, ctx))

    def record_suppression(self, pattern_id, ctx) -> int:
        """The half-open counter, with the same running-total contract as the real store.

        Not a stub returning 0: 0 % trial_every == 0, so a stub would put every
        suppressed pattern on trial immediately and the exclusion would never be
        observable in any test in this file.
        """
        self.suppressed[pattern_id] = self.suppressed.get(pattern_id, 0) + 1
        return self.suppressed[pattern_id]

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

    `parallel_bool_mappings` is set so `gas.bitmap_role_packing` is a live candidate too.
    With one candidate the assertion below cannot fail: the breaker never empties the
    set, so the sole survivor is admitted on trial and the test would report "the
    contract path ignores the blacklist" for a starved candidate list instead. Two
    candidates separate the two outcomes, and the second one is asserted to survive.
    """
    threshold(2)
    immutable = "gas.immutable_or_constant"
    other = "gas.bitmap_role_packing"
    facts = _facts(statevars_written_only_in_ctor=["owner"], parallel_bool_mappings=2)
    r = ConstrainedRetriever(_Failures(flat={immutable: 5}), load_patterns(),
                             load_preconditions())
    baseline = ConstrainedRetriever(None, load_patterns(), load_preconditions())
    live = {c.pattern.id for c in baseline.retrieve_contract({"C.f()": facts}, top_k=8).candidates}
    assert {immutable, other} <= live, \
        "both must be live candidates, or the exclusion below proves nothing"

    res = r.retrieve_contract({"C.f()": facts}, top_k=8)
    assert immutable in res.excluded
    assert "blacklisted" in res.excluded[immutable]
    assert all(c.pattern.id != immutable for c in res.candidates)
    assert any(c.pattern.id == other for c in res.candidates), \
        "the un-blacklisted candidate must survive, or the set was starved rather than filtered"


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


# ----------------------------------------------------- the breaker has to be able to re-close

@pytest.fixture
def trial_every():
    """Set the half-open trial period for one test and put it back."""
    loop = CONFIG.loop
    original = loop.failure_trial_every

    def _set(n: int) -> int:
        object.__setattr__(loop, "failure_trial_every", n)
        return n

    yield _set
    object.__setattr__(loop, "failure_trial_every", original)


def test_an_open_breaker_admits_a_trial(threshold, trial_every):
    """The half-open state, and the reason the exclusion could be turned on at all.

    Without it the breaker is a sentence with the word "recoverable" on it. An excluded
    pattern is never proposed, so it never fails again and its streak freezes at the
    threshold; `record_success` is the only thing that clears a streak and it can only
    fire on a round the pattern took part in. So the single path back is to let it try.
    """
    threshold(2)
    trial_every(4)
    store = _Failures(flat={CACHE: 5})
    facts = _facts()

    for attempt in (1, 2, 3):
        res = _retrieve(store, facts)
        assert CACHE in res.excluded, f"suppression {attempt} should still be withheld"
        assert CACHE not in res.admitted

    res = _retrieve(store, facts)
    assert CACHE not in res.excluded
    assert CACHE in res.admitted, "the fourth suppression is the trial"
    assert "on trial after 4 suppressed proposals" in res.admitted[CACHE]
    assert any(c.pattern.id == CACHE for c in res.candidates), \
        "a trial that never reaches the candidate list is not a trial"


def test_the_breaker_never_empties_the_candidate_set(threshold):
    """The regression test for the collapse.

    At threshold 3 over two graph-warmed passes on the reentrancy class, the full system
    fell from 22 verified repairs to 0 and 29 of 31 contracts produced no round at all.
    The exclusion cascades: the top-ranked repair trips, the next-ranked one is proposed
    in its place, fails, trips too, and retrieval ends up returning nothing. A mechanism
    that is allowed to cost a round is not allowed to cost the contract.
    """
    threshold(3)
    every_pattern_is_discredited = {p.id: 9 for p in load_patterns()}
    res = _retrieve(_Failures(flat=every_pattern_is_discredited), _facts())

    assert res.candidates, \
        "every candidate was blacklisted and retrieval returned nothing -- this is the " \
        "cascade that took 22 verified repairs to 0"
    survivor = res.candidates[0].pattern.id
    assert survivor in res.admitted
    assert "every candidate was blacklisted" in res.admitted[survivor]
    assert survivor not in res.excluded, \
        "the rescued pattern must not also be reported as excluded"


def test_the_rescue_takes_the_shortest_streak(threshold):
    """Which one is admitted is a decision, so it is asserted rather than left to dict order.

    The least-discredited candidate: fewest consecutive failures in this context, then
    fewest cumulative failures, then id. Ordering by id alone would hand the slot to
    whichever pattern sorts first, which is how an arbitrary choice becomes a measured
    result nobody can reproduce.
    """
    threshold(2)
    streaks = {"vuln.explicit_overflow_check": 9, CACHE: 3,
               "gas.short_circuit_ordering": 7}
    res = _retrieve(_Failures(flat={k: 9 for k in streaks}, streaks=streaks), _facts())

    assert [c.pattern.id for c in res.candidates] == [CACHE], \
        "the shortest streak wins the trial slot"
    assert "shortest failure streak (3)" in res.admitted[CACHE]


def test_a_trial_is_not_offered_while_a_clean_candidate_exists(threshold):
    """The rescue is a floor, not a preference.

    It fires only when the blacklist would leave nothing. A pattern with no failures here
    is a better answer than a discredited one on trial, and a floor that fired whenever
    *any* pattern was excluded would quietly restore the pre-blacklist behaviour while
    the logs claimed a mechanism was running.
    """
    threshold(2)
    res = _retrieve(_Failures(flat={CACHE: 5}), _facts())

    assert CACHE in res.excluded
    assert CACHE not in res.admitted
    assert res.candidates, "the un-blacklisted patterns are still there"
    assert all(c.pattern.id != CACHE for c in res.candidates)


def test_the_trial_admission_reaches_the_artefact():
    """`RetrievalResult.admitted` read by nobody would be the defect this repo keeps finding.

    A field that is declared, populated and never consumed is how `failure_penalty` came
    to be multiplied into a score the planner did not read -- live, correct, and unable to
    affect anything. The floor and the trial are only measurable if the count leaves the
    retriever, so this pins the path: retriever -> optimise -> corpus row -> table.
    """
    import dataclasses
    import inspect
    import pathlib

    from solsmith import optimise as opt
    from solsmith.retrieval.retriever import RetrievalResult

    fields = {f.name for f in dataclasses.fields(RetrievalResult)}
    assert "admitted" in fields

    for cls in (opt.RoundOutcome, opt.OptimiseReport):
        names = {f.name for f in dataclasses.fields(cls)}
        assert "on_trial" in names, f"{cls.__name__} drops the trial count"
        assert "blacklisted" in names, f"{cls.__name__} drops the exclusion count"

    src = inspect.getsource(opt.optimise)
    assert "retrieval.admitted" in src or "r.admitted" in src, (
        "optimise never reads RetrievalResult.admitted, so every trial admission is "
        "invisible and `blacklisted` alone cannot be interpreted")

    for script in ("scripts/run_corpus.py", "scripts/run_ablation.py"):
        text = pathlib.Path(script).read_text()
        assert "on_trial" in text, f"{script} does not carry the trial count"


# ------------------------------------- what the exclusion actually costs under this patcher

def test_excluding_the_repair_promotes_one_the_patcher_cannot_apply(threshold):
    """The mechanism behind the 5 repairs the blacklist still costs on this class.

    `DeterministicPatcher` registers rules for 5 of the library's 16 patterns, so a round
    that selects one of the other 11 can only no-op. Excluding `vuln.cei_reorder` -- one
    of the five that does anything -- promotes `vuln.nonreentrant_guard`, which is one of
    the eleven that cannot. The round is then spent and nothing is written.

    That is the signature on every contract the blacklist cost a repair: rounds run,
    exclusions are recorded, and every rejection reads `patcher no-op`.

    The consequence for the ablation is the part worth keeping. On the deterministic arm
    `no_feedback` measures the blacklist *and* the rule library's coverage together, and
    the coverage term is the larger one -- so the arm cannot price the mechanism on its
    own. That is an argument for running it with a patcher that can attempt any pattern,
    not for a different threshold.
    """
    rules = set(DeterministicPatcher().rules)
    library = {p.id for p in load_patterns()}
    assert rules < library, "the patcher now covers the whole library; re-read this test"

    facts = FunctionFacts("C.withdraw()", "C.withdraw()", "public", "0.4.26")
    facts.n_external_calls = 1
    facts.state_write_after_call = True
    facts.repeated_state_reads = {"balances": 2}

    threshold(3)
    clean = _retrieve(_Failures(), facts).candidates
    assert clean, "no candidates at all; the fixture no longer exercises anything"
    assert clean[0].pattern.id in rules, (
        "the top candidate is already un-appliable, so this test cannot show a change")

    after = _retrieve(_Failures(flat={clean[0].pattern.id: 3}), facts).candidates
    assert after, "the floor should have kept the candidate set non-empty"
    assert after[0].pattern.id != clean[0].pattern.id, "the exclusion did not take effect"
    assert after[0].pattern.id not in rules, (
        f"expected the exclusion to promote a pattern the rule library cannot apply; "
        f"{clean[0].pattern.id} -> {after[0].pattern.id}, which does have a rule")


def test_the_two_kinds_of_trial_are_distinguishable(threshold, trial_every):
    """A periodic trial and a floor rescue mean opposite things about the mechanism.

    The periodic one is the breaker testing whether a context is still wrong. The floor is
    the cascade running to the end of the candidate list and being *caught* -- the failure
    mode that took 22 verified repairs to 0 is still occurring, and only the guard is
    stopping it. An arm reporting one `on trial` total cannot tell a working breaker from
    a blacklist that excludes everything and is rescued by its own floor.

    Classified in the retriever rather than by matching the prefix of `admitted`'s prose,
    because four counters in this repository are already coupled to sentences.
    """
    threshold(2)
    trial_every(4)

    # Everything discredited: the exclusion empties the set and the floor has to fire.
    everything = {p.id: 9 for p in load_patterns()}
    res = _retrieve(_Failures(flat=everything), _facts())
    assert res.candidates
    kinds = {res.trial_kind[c.pattern.id] for c in res.candidates
             if c.pattern.id in res.trial_kind}
    assert kinds == {"floor"}, f"expected a floor rescue, got {kinds}"

    # One pattern discredited, others clean: no trial at all until the timer comes round.
    store = _Failures(flat={CACHE: 5})
    facts = _facts()
    for _ in range(3):
        _retrieve(store, facts)
    res = _retrieve(store, facts)
    assert res.trial_kind.get(CACHE) == "periodic", (
        "the fourth suppression is the periodic trial, not a floor rescue")


def test_the_trial_kind_reaches_the_artefact():
    """Declared-and-unread is the defect this whole mechanism keeps producing."""
    import dataclasses
    import inspect
    import pathlib

    from solsmith import optimise as opt
    from solsmith.retrieval.retriever import RetrievalResult

    assert "trial_kind" in {f.name for f in dataclasses.fields(RetrievalResult)}
    for cls in (opt.RoundOutcome, opt.OptimiseReport):
        assert "on_trial_floor" in {f.name for f in dataclasses.fields(cls)}, \
            f"{cls.__name__} cannot distinguish a floor rescue from a periodic trial"
    assert "trial_kind" in inspect.getsource(opt.optimise)

    corpus = pathlib.Path("scripts/run_corpus.py").read_text()
    for field_name in ("on_trial_floor", "blacklisted_patterns", "on_trial_patterns"):
        assert field_name in corpus, f"run_corpus drops {field_name}"
    assert "blacklisted_patterns" in pathlib.Path("scripts/run_ablation.py").read_text()
