"""Joint patch planning as constrained subset selection.

Prior work applies patches greedily and in a fixed order: GasAgent runs Seeker patterns
first, then Innovator patterns on top; SCPatcher runs one knowledge-guided pass then a
CoT pass. Neither reasons about whether two patches can coexist.

Once gas patterns and repair patterns live in one graph, coexistence stops being a
detail and becomes the problem. Concrete antagonisms in the seed library alone:

    gas.storage_to_memory_cache  <-> vuln.cei_reorder
        the repair moves state writes ahead of the external call, which invalidates
        the cached read the optimization introduced

    gas.unchecked_increment      <-> vuln.explicit_overflow_check
        directly contradictory instructions on the same expression

    gas.immutable_or_constant    <-> vuln.unguarded_initializer
        a slot written by an initializer cannot be `immutable`

    vuln.access_control_modifier  --ENABLES-->  gas.bitmap_role_packing
        the repair introduces the role registry that the optimization then compacts;
        selecting the pair is worth more than the sum of its parts

So planning is a maximum-weight independent-set problem on the conflict graph, with a
synergy bonus along ENABLES edges:

    maximise   sum_p [ alpha * g(p) + beta * s(p) ]  +  sum_{(p,q) in ENABLES} gamma
    subject to no two selected patterns joined by CONFLICTS_WITH

MWIS is NP-hard, but candidate sets after constrained retrieval are small (<= ~10), so
exact search is affordable up to a threshold and beam search covers the tail.

Sweeping (alpha, beta) traces a gas-vs-security Pareto frontier -- an artefact none of
the four source systems can produce, because none optimises both objectives at once.
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass, field

from ..config import CONFIG
from ..kg.schema import EquivalenceMode, PatternFamily
from .retriever import RetrievalResult, ScoredPattern

SYNERGY_BONUS = 0.15
EXACT_SEARCH_LIMIT = 14      # 2^14 subsets is still trivial; beyond this, beam search


@dataclass
class Plan:
    patches: list[ScoredPattern] = field(default_factory=list)
    objective: float = 0.0
    equivalence_mode: EquivalenceMode = EquivalenceMode.STRICT
    notes: list[str] = field(default_factory=list)

    @property
    def pattern_ids(self) -> list[str]:
        return [p.pattern.id for p in self.patches]

    def required_mode(self) -> EquivalenceMode:
        """A plan containing any repair must be checked under CONDITIONAL equivalence.

        A pure optimization plan must be indistinguishable from the original on every
        input. Mix in a repair and that requirement is not merely relaxed, it inverts on
        the exploit path: the patched contract MUST differ there, or nothing was
        repaired. The verifier reads this field to pick its oracle.
        """
        if any(p.pattern.family is PatternFamily.VULN for p in self.patches):
            return EquivalenceMode.CONDITIONAL
        return EquivalenceMode.STRICT


class PatchPlanner:
    def __init__(self, alpha: float | None = None, beta: float | None = None,
                 gamma: float = SYNERGY_BONUS, conflict_aware: bool = True):
        self.alpha = CONFIG.loop.alpha_gas if alpha is None else alpha
        self.beta = CONFIG.loop.beta_security if beta is None else beta
        self.gamma = gamma
        # `no_planner`: select greedily by score and let CONFLICTS_WITH go unread, which
        # is what both source systems do -- GasAgent applies Seeker patterns then
        # Innovator patterns on top, SCPatcher runs a knowledge pass then a CoT pass, and
        # neither asks whether the second rewrite invalidates the first. The plan this
        # produces is the one prior work would have produced from the same candidates.
        self.conflict_aware = conflict_aware

    # ------------------------------------------------------------------ objective
    def _value(self, subset: tuple[ScoredPattern, ...]) -> float:
        """The MWIS objective: weighted value, discounted by prior contextual failures.

        `sp.penalty` is 1.0 unless this pattern has failed before in this structural
        context, and multiplying by it here is what makes the contextual blacklist a
        *planning* mechanism rather than a stored number. It was not here, and the
        `no_feedback` ablation returned a null because of it: `failure_penalty` was
        multiplied into `ScoredPattern.score`, this function reads the two components
        instead, and `score` reached only `_greedy`, `_beam` and the LLM prompt. A
        mechanism described as self-improvement could not move a plan.

        Applied to the weighted sum rather than to each component, so a pattern that has
        failed repeatedly here is discounted on whichever axis it was contributing --
        which is the point, since the failure was of the pattern and not of one objective.
        """
        ids = {sp.pattern.id for sp in subset}
        total = sum((self.alpha * sp.gas_component + self.beta * sp.security_component)
                    * sp.penalty for sp in subset)
        for sp in subset:
            total += self.gamma * len(set(sp.pattern.enables) & ids)
        return total

    @staticmethod
    def _feasible(subset: tuple[ScoredPattern, ...]) -> bool:
        ids = {sp.pattern.id for sp in subset}
        for sp in subset:
            if ids & set(sp.pattern.conflicts_with):
                return False
        return True

    # ------------------------------------------------------------------ search
    def plan(self, retrieval: RetrievalResult) -> Plan:
        cands = retrieval.candidates
        if not cands:
            return Plan(notes=["no applicable patterns after constrained retrieval"])

        best: tuple[float, tuple[ScoredPattern, ...]] = (float("-inf"), ())
        if not self.conflict_aware:
            best = self._greedy(cands)
        elif len(cands) <= EXACT_SEARCH_LIMIT:
            for r in range(1, len(cands) + 1):
                for subset in itertools.combinations(cands, r):
                    if not self._feasible(subset):
                        continue
                    v = self._value(subset)
                    if v > best[0]:
                        best = (v, subset)
        else:
            best = self._beam(cands, width=16)

        plan = Plan(patches=list(best[1]), objective=best[0])
        plan.equivalence_mode = plan.required_mode()

        selected = set(plan.pattern_ids)
        for sp in plan.patches:
            blocked = set(sp.pattern.conflicts_with) & {
                c.pattern.id for c in cands}
            if not blocked:
                continue
            if self.conflict_aware:
                plan.notes.append(
                    f"{sp.pattern.id} selected; mutually exclusive with {sorted(blocked)} "
                    f"which were therefore dropped from this round"
                )
            elif blocked & selected:
                # The note the ablated arm owes the reader: this plan contains a pair the
                # graph says cannot coexist, and it was selected anyway. Recording it here
                # is what lets `run_ablation.py` count antagonistic plans rather than
                # inferring them from a worse funnel -- the mechanism, not just the score.
                plan.notes.append(
                    f"CONFLICT IGNORED: {sp.pattern.id} planned alongside "
                    f"{sorted(blocked & selected)}"
                )
        return plan

    def _greedy(self, cands: list[ScoredPattern]):
        """Highest score first, keep anything that improves the objective, never check
        feasibility. Note this is not simply "take everything": a pattern whose measured
        gas cost outweighs its security value still lowers the objective, and prior work
        would not apply it either. The only thing given up is the independence
        constraint."""
        chosen: tuple[ScoredPattern, ...] = ()
        value = 0.0
        for sp in sorted(cands, key=lambda c: c.score, reverse=True):
            trial = chosen + (sp,)
            v = self._value(trial)
            if v > value:
                chosen, value = trial, v
        return value, chosen

    def _beam(self, cands: list[ScoredPattern], width: int):
        beam: list[tuple[float, tuple[ScoredPattern, ...]]] = [(0.0, ())]
        for sp in sorted(cands, key=lambda c: c.score, reverse=True):
            nxt = list(beam)
            for _, subset in beam:
                trial = subset + (sp,)
                if self._feasible(trial):
                    nxt.append((self._value(trial), trial))
            nxt.sort(key=lambda x: x[0], reverse=True)
            beam = nxt[:width]
        return beam[0]

    # ------------------------------------------------------------------ frontier
    def pareto_frontier(self, retrieval: RetrievalResult,
                        steps: int = 11) -> list[tuple[float, Plan]]:
        """Sweep alpha from 0 (security-only) to 1 (gas-only).

        Produces the headline results figure: for each weighting, the plan the system
        would choose and the gas/security position it lands on.
        """
        out = []
        for i in range(steps):
            # `steps=1` is a reachable CLI argument and `i / (steps - 1)` divides by zero
            # on it; one step means one weighting, and the sensible one is this planner's.
            a = self.alpha if steps == 1 else i / (steps - 1)
            # `conflict_aware` is carried, and dropping it was a silent hole: a planner
            # configured for the `no_planner` arm would hand back a frontier computed by
            # conflict-*aware* sub-planners, so the sweep would quietly measure the full
            # system under the ablation's name. `gamma` was already carried, which is
            # what made the omission easy to miss.
            sub = PatchPlanner(alpha=a, beta=1.0 - a, gamma=self.gamma,
                               conflict_aware=self.conflict_aware)
            out.append((a, sub.plan(retrieval)))
        return out
