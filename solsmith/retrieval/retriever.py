"""Constrained retrieval over the SolSmith KG.

Four stages, replacing SCPatcher's (syntactic filter -> GUF rescore -> clone dedup):

  S1  HARD APPLICABILITY   every `REQUIRES` precondition must hold on the target
                           function. A graph filter, not a similarity threshold.

  S2  SAFETY EXCLUSION     drop any GAS pattern whose `MAY_VIOLATE` names a
                           SecurityProperty the function currently HOLDS. This is the
                           step that has no analogue in prior work: GasAgent discovers
                           such damage only after the Executor's post-hoc Slither audit,
                           by which point a whole refactor round has been spent.

  S3  EVIDENCE RANKING     score by measured effect, not popularity.
                             GAS  : Empirical Saving Score from `Instance` deltas
                             VULN : Repair Efficacy Score, severity-weighted and
                                    discounted by the fix's own measured gas cost
                           Both multiplied by a contextual failure penalty.

  S4  DEDUPLICATION        collapse `SUBSUMES` chains, keeping the general pattern.
                           Structural, whereas SCPatcher relies on clone-id heuristics
                           and GasAgent needs a manual sub-pattern/original triage.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from ..config import CONFIG
from ..kg.schema import Pattern, PatternFamily, PatternScope, Precondition, Severity
from ..kg.store import FAILURE_KEYS, GraphStore, failure_context
from .constraints import FunctionFacts, active_preconditions

SEVERITY_WEIGHT = {
    Severity.HIGH: 1.0,
    Severity.MEDIUM: 0.55,
    Severity.LOW: 0.25,
    Severity.INFORMATIONAL: 0.05,
}


@dataclass
class ScoredPattern:
    """A candidate pattern with its measured value and its contextual discount.

    `score` is the value *after* the contextual failure penalty; `gas_component` and
    `security_component` are the raw measurements, kept unpenalised because they are what
    the tables report and what evidence means. `penalty` is carried separately because the
    planner needs it and cannot recover it from the other three.

    That last field is the fix for a defect the `no_feedback` ablation found by returning
    a null. `failure_penalty` was multiplied into `score`, and `PatchPlanner._value` --
    the MWIS objective that actually selects the plan -- sums `gas_component` and
    `security_component` and never reads `score`. So the contextual blacklist, which is
    the claimed advance over GasAgent's flat global one, could not influence a plan at
    all: `.score` reached only the greedy fallback (`no_planner`'s arm), the beam search
    above 14 candidates, and the number displayed in the LLM prompt.
    """

    pattern: Pattern
    score: float
    gas_component: float = 0.0
    security_component: float = 0.0
    n_evidence: int = 0
    rationale: str = ""
    # 1.0 when no failures are on record for this pattern in this structural context.
    penalty: float = 1.0


@dataclass
class RetrievalResult:
    facts: FunctionFacts
    candidates: list[ScoredPattern] = field(default_factory=list)
    excluded: dict[str, str] = field(default_factory=dict)   # pattern_id -> reason
    # Patterns an open breaker would have excluded and that were let through anyway, with
    # the reason. Held apart from `excluded` because they are opposite outcomes, and
    # recorded at all because a trial admission is the mechanism's only route back: a run
    # that cannot say which patterns are on trial cannot explain why one it blacklisted
    # reappeared three contracts later.
    admitted: dict[str, str] = field(default_factory=dict)   # pattern_id -> reason
    # pattern_id -> "periodic" | "floor". The two admissions mean opposite things about
    # the mechanism and `admitted` alone cannot separate them: a periodic trial is the
    # breaker testing whether a context is still wrong, while a floor rescue is the
    # cascade reaching the end of the candidate list and being caught. An arm whose
    # admissions are mostly floor rescues has a blacklist that excluded everything and
    # was saved by its own guard, which is not the same finding as one that trialled.
    # Classified here rather than by matching the prefix of `admitted`'s prose, because
    # this repository has four counters coupled to sentences already.
    trial_kind: dict[str, str] = field(default_factory=dict)
    active_preconditions: set[str] = field(default_factory=set)
    # pattern_id -> the one precondition its `FAILED_IN` edges are keyed on here. Set by
    # `_apply_blacklist` for every pattern it sees, which is every candidate on both
    # retrieval paths, and read back by the writers in `optimise` and the dual loop.
    # Carried on the result rather than recomputed by each writer so that the edge a
    # failure writes cannot drift from the edge the next retrieval reads: two copies of
    # "which precondition is this keyed on" is how the previous key stayed coarse for as
    # long as it did without anything disagreeing out loud.
    failure_keys: dict[str, list[str]] = field(default_factory=dict)


class ConstrainedRetriever:
    def __init__(self, store: GraphStore | None, patterns: list[Pattern],
                 preconditions: list[Precondition], priors=None,
                 safety_edges: bool = True, constraints: bool = True):
        self.store = store
        self.patterns = patterns
        self.preconds = {c.id: c for c in preconditions}
        # Measured seed priors, used when no graph is attached. Same numbers, same
        # equivalence gate -- see kg/priors.py. Without either source every gas pattern
        # scores 0 and the planner picks repairs at every alpha.
        self.priors = priors
        # Set False to reproduce prior systems, which have no cross-family tension edges
        # at all: GasAgent audits for damage after the fact and SCPatcher never considers
        # gas. This is the `no_safety_edges` ablation in eval/metrics.ABLATIONS, and the
        # sequential baseline in scripts/run_baseline.py depends on it to be faithful.
        self.safety_edges = safety_edges
        # Set False for the `no_constraints` ablation: stage S1 stops *filtering* and
        # every in-scope pattern reaches the ranker, which is what similarity-only
        # retrieval does. The exclusion reasons are still recorded, so the arm reports
        # which patterns it proposed on functions that cannot host them rather than only
        # how many -- a list of names is diagnosable and a count is not.
        self.constraints = constraints

    # ------------------------------------------------------------------ scoring
    def empirical_saving_score(self, pattern_id: str, solc: str) -> tuple[float, int]:
        """Median measured runtime gas delta, damped by evidence count.

        Signed so that a saving is positive. Version-matched evidence is weighted
        double, since a rewrite's payoff is compiler-version sensitive (a point neither
        SCPatcher's GUF nor GasAgent's flat library captures at all).
        """
        def seeded() -> tuple[float, int]:
            """The measured calibration, or a plain zero when none is committed.

            Reached from three places, and it used to be reachable from one. A graph is
            *additional* evidence, so an empty one must leave the priors standing --
            otherwise attaching Neo4j silently deletes the only measurements the system
            has, which on this library means `gas.storage_to_memory_cache` at (121.99, 3)
            going to zero and the gas half of the objective going quiet with it.
            """
            return self.priors.score(pattern_id, solc) if self.priors else (0.0, 0)

        if self.store is None:
            return seeded()
        with self.store.session() as s:
            rows = s.run(
                """MATCH (i:Instance)-[e:EVIDENCE_FOR]->(p:Pattern {id:$pid})
                   WHERE i.equivalence_verified = true
                   RETURN e.runtime_delta AS d, e.solc_version AS v""",
                pid=pattern_id,
            ).data()
        if not rows:
            return seeded()
        weighted: list[float] = []
        for r in rows:
            if r["d"] is None:
                continue
            w = 2.0 if r["v"] and r["v"].startswith(solc.rsplit(".", 1)[0]) else 1.0
            weighted.extend([-float(r["d"])] * int(w))
        if not weighted:
            # Rows exist but carry no delta -- an Instance written before its gas
            # measurement landed. That is absence of evidence, not evidence of nothing.
            return seeded()
        weighted.sort()
        median = weighted[len(weighted) // 2]
        return median * math.log1p(len(rows)), len(rows)

    def repair_efficacy_score(self, p: Pattern, solc: str) -> float:
        """Severity-weighted expected security gain, discounted by the repair's gas cost.

        Repairs are not free: `vuln.nonreentrant_guard` costs roughly a cold SSTORE pair.
        Carrying that cost in the score is what lets the planner trade gas against
        security on a single axis instead of running two disconnected pipelines.
        """
        base = SEVERITY_WEIGHT.get(p.severity, 0.3) if p.severity else 0.3
        cost, _ = self.empirical_saving_score(p.id, solc)   # negative for gas-costly fixes
        return base + CONFIG.loop.alpha_gas * _normalise_gas(cost) * 0.25

    # ------------------------------------------------------------------ pipeline
    def _apply_blacklist(self, patterns: list[Pattern], ctx: set[str],
                         res: RetrievalResult) -> tuple[list[Pattern], dict[str, int]]:
        """S3: the contextual blacklist. One implementation, two callers.

        `retrieve` and `retrieve_contract` each carried a copy, and the comment on the
        second one said why that was dangerous without preventing it: applying the
        exclusion on one path and not the other makes half the pipeline act on evidence
        the other half ignores. A shared method is the structural version of that
        comment.

        Two numbers drive two different decisions. `count` is cumulative and feeds the
        soft discount in S4. `streak` is consecutive failures since the last success and
        opens the breaker -- cumulative exclusion would eventually remove every pattern
        that has ever failed, including one that succeeds nine times in ten.

        Two rules keep an open breaker from being a sentence, and the second is the
        reason this stage could be turned on at all:

        * **A trial every `failure_trial_every` suppressions.** Without it an excluded
          pattern is never proposed, never succeeds, and never clears -- a breaker with
          no half-open state.
        * **The breaker never empties the candidate set.** Exclusion cascades: the
          top-ranked repair trips, the next is proposed in its place, fails, trips too,
          until retrieval returns nothing. Measured at threshold 3 over the reentrancy
          class, that took the full system from 22 verified repairs to 0, with 29 of 31
          contracts producing no round at all. So when every survivor is blacklisted the
          least-discredited one is admitted on trial. The mechanism may cost a round; it
          may not cost the contract.
        """
        blacklist_n = CONFIG.loop.failure_blacklist_n
        trial_every = max(1, CONFIG.loop.failure_trial_every)

        def where(key: list[str]) -> str:
            # The key the streak was read on, not the whole active set: naming every
            # active precondition described a context the count was never scoped to.
            return ", ".join(key) or "no active precondition"

        failures: dict[str, int] = {}
        eligible: list[Pattern] = []
        withheld: list[tuple[int, int, Pattern]] = []

        scheme = CONFIG.loop.failure_key
        if scheme not in FAILURE_KEYS:
            raise ValueError(f"SOLSMITH_FAILURE_KEY={scheme!r}; expected one of "
                             f"{', '.join(FAILURE_KEYS)}")
        for p in patterns:
            key = failure_context(ctx, p.requires if scheme == "requires" else ())
            res.failure_keys[p.id] = key
            n = self.store.failure_count(p.id, key) if self.store is not None else 0
            failures[p.id] = n
            streak = (self.store.failure_streak(p.id, key)
                      if self.store is not None and blacklist_n else 0)
            if not blacklist_n or streak < blacklist_n:
                eligible.append(p)
                continue
            # Reachable only with a store: without one `streak` is 0, below any threshold.
            assert self.store is not None
            suppressed = self.store.record_suppression(p.id, key)
            if suppressed % trial_every == 0:
                res.admitted[p.id] = (
                    f"on trial after {suppressed} suppressed proposals "
                    f"({streak} consecutive failures where {where(key)})")
                res.trial_kind[p.id] = "periodic"
                eligible.append(p)
                continue
            res.excluded[p.id] = (
                f"contextually blacklisted: {streak} consecutive failures where "
                f"{where(key)}")
            withheld.append((streak, n, p))

        if not eligible and withheld:
            withheld.sort(key=lambda t: (t[0], t[1], t[2].id))
            streak, _, best = withheld[0]
            del res.excluded[best.id]
            res.admitted[best.id] = (
                f"on trial: every candidate was blacklisted here, and this one has the "
                f"shortest failure streak ({streak}) where "
                f"{where(res.failure_keys[best.id])}")
            res.trial_kind[best.id] = "floor"
            eligible.append(best)

        return eligible, failures

    def retrieve(self, facts: FunctionFacts, top_k: int = 8,
                 scope: PatternScope = PatternScope.FUNCTION) -> RetrievalResult:
        """Retrieve for one function.

        `scope` selects which half of the library is in play. Contract-scoped patterns
        (declaration rewrites like immutable promotion or struct packing) are retrieved
        once per contract via `retrieve_contract`, not once per function -- otherwise the
        same edit is proposed as many times as the contract has functions.
        """
        res = RetrievalResult(facts=facts)
        res.active_preconditions = active_preconditions(self.preconds.values(), facts)
        survivors: list[Pattern] = []

        # --- S1: hard applicability -------------------------------------------------
        for p in self.patterns:
            if p.scope is not scope:
                continue
            missing = [r for r in p.requires if r not in res.active_preconditions]
            if missing:
                res.excluded[p.id] = f"unmet preconditions: {', '.join(missing)}"
                if self.constraints:
                    continue
                # `no_constraints`: the reason is recorded and then ignored, so the arm
                # can name the patterns it proposed anyway. A pattern is both excluded
                # and a candidate here, which is exactly the state similarity-only
                # retrieval is in and has no vocabulary to describe.
            survivors.append(p)

        # --- S2: safety exclusion ---------------------------------------------------
        # A MAY_VIOLATE edge fires only when its `when` guard is satisfied by the
        # function's active preconditions. Without the guard this stage refused storage
        # caching on every pure view function -- correct in form, useless in practice.
        kept: list[Pattern] = []
        for p in survivors:
            endangered = [
                gv.property for gv in p.may_violate
                if gv.property in facts.holds_properties
                and gv.fires(res.active_preconditions)
            ]
            if self.safety_edges and p.family is PatternFamily.GAS and endangered:
                res.excluded[p.id] = (
                    f"would endanger currently-held property/ies: {', '.join(endangered)}"
                )
                continue
            kept.append(p)

        # --- S3: contextual blacklist -----------------------------------------------
        # The exclusion half of the feedback mechanism, and the half that was missing.
        #
        # `failure_penalty` discounts a pattern that has failed here before, and the
        # discount is real but out of range: measurement put the point at which it flips
        # a plan at 0.0244, which is forty failures of one pattern in one context, against
        # eighteen as the most two passes over 31 contracts ever accumulated. So the arm
        # that removes the mechanism returned a result byte-identical to keeping it.
        #
        # A blacklist excludes. GasAgent's does, globally and permanently; the claim made
        # here is that ours is *contextual* -- the same pattern stays available wherever
        # its failures were not recorded. That claim needs an exclusion to be about.
        # Recorded in `excluded` with the count and the context, so a run says which
        # patterns it stopped proposing and on what evidence, rather than only how many.
        # Two numbers, because the two decisions are different questions. `count` is the
        # cumulative history and drives the soft discount. `streak` is consecutive
        # failures since the last success and drives the exclusion -- a circuit breaker,
        # so a context that stops being wrong for a pattern lets it back in. Excluding on
        # the cumulative count would eventually remove every pattern that ever fails.
        eligible, failures = self._apply_blacklist(kept, res.active_preconditions, res)

        # --- S4: evidence ranking ---------------------------------------------------
        scored: list[ScoredPattern] = []
        for p in eligible:
            penalty = 1.0 / (1.0 + failures[p.id])
            if p.family is PatternFamily.GAS:
                raw, n = self.empirical_saving_score(p.id, facts.solc_version)
                g = _normalise_gas(raw)
                sp = ScoredPattern(p, g * penalty, gas_component=g, n_evidence=n,
                                   penalty=penalty,
                                   rationale=f"median measured saving over {n} instances")
            else:
                sec = self.repair_efficacy_score(p, facts.solc_version)
                sp = ScoredPattern(p, sec * penalty, security_component=sec,
                                   penalty=penalty,
                                   rationale=f"severity={p.severity.value if p.severity else '?'}")
            scored.append(sp)

        # --- S5: SUBSUMES dedup -----------------------------------------------------
        subsumed = {t for sp in scored for t in sp.pattern.subsumes}
        scored = [sp for sp in scored if sp.pattern.id not in subsumed]

        scored.sort(key=lambda s: s.score, reverse=True)
        res.candidates = scored[:top_k]
        return res


    def retrieve_contract(self, facts_by_function: dict[str, FunctionFacts],
                          top_k: int = 8) -> RetrievalResult:
        """Retrieve contract-scoped patterns once, using the union of function facts.

        A declaration-level rewrite is applicable if ANY function witnesses its
        precondition (a struct is packable regardless of which function touches it), but
        it is unsafe if ANY function would lose a property it currently holds -- so the
        union is taken over preconditions and the intersection over held properties.
        """
        if not facts_by_function:
            return RetrievalResult(facts=None)  # type: ignore[arg-type]

        merged = next(iter(facts_by_function.values()))
        union: set[str] = set()
        held: set[str] | None = None
        for f in facts_by_function.values():
            union |= active_preconditions(self.preconds.values(), f)
            held = set(f.holds_properties) if held is None else (held & f.holds_properties)

        res = RetrievalResult(facts=merged)
        res.active_preconditions = union
        held = held or set()

        survivors = []
        for p in self.patterns:
            if p.scope is not PatternScope.CONTRACT:
                continue
            missing = [r for r in p.requires if r not in union]
            if missing:
                res.excluded[p.id] = f"unmet preconditions: {', '.join(missing)}"
                if self.constraints:
                    continue
            endangered = [gv.property for gv in p.may_violate
                          if gv.property in held and gv.fires(union)]
            if self.safety_edges and p.family is PatternFamily.GAS and endangered:
                res.excluded[p.id] = (
                    f"would endanger currently-held property/ies: {', '.join(endangered)}"
                )
                continue
            survivors.append(p)

        # The same contextual blacklist as the per-function path. Applying it in one place
        # and not the other would make the contract-scoped retrieval round quietly ignore
        # evidence the function-scoped one acts on, which is the shape of defect this
        # mechanism has already produced twice.
        eligible, failures = self._apply_blacklist(survivors, union, res)
        scored = []
        for p in eligible:
            penalty = 1.0 / (1.0 + failures[p.id])
            if p.family is PatternFamily.GAS:
                raw, n = self.empirical_saving_score(p.id, merged.solc_version)
                g = _normalise_gas(raw)
                scored.append(ScoredPattern(p, g * penalty, gas_component=g, n_evidence=n,
                                            penalty=penalty,
                                            rationale=f"contract-scoped; {n} measured instances"))
            else:
                sec = self.repair_efficacy_score(p, merged.solc_version)
                scored.append(ScoredPattern(p, sec * penalty, security_component=sec,
                                            penalty=penalty,
                                            rationale="contract-scoped repair"))
        subsumed = {t for sp in scored for t in sp.pattern.subsumes}
        scored = [sp for sp in scored if sp.pattern.id not in subsumed]
        scored.sort(key=lambda s: s.score, reverse=True)
        res.candidates = scored[:top_k]
        return res


def _normalise_gas(raw: float) -> float:
    """Squash an unbounded gas figure into [-1, 1] so it is commensurate with severity."""
    return math.tanh(raw / 5000.0)
