"""Evaluation metrics.

CPR / ERR / ORR are carried over from SCPatcher so repair numbers are directly
comparable. Gas ratios are carried over from GasAgent for the same reason. Three metrics
are new and exist because the joint, equivalence-checked setting has no established
yardstick:

  SEPR   Strict Equivalence Pass Rate      -- share of pure-optimization rounds proven or
                                              fuzz-verified indistinguishable
  CEPR   Conditional Equivalence Pass Rate -- share of repair rounds that are benign-
                                              equivalent AND demonstrably fix the exploit
  JOR    Joint Optimization Rate           -- share of contracts where gas fell, findings
                                              fell, and equivalence held, all at once

JOR is the headline number. It is deliberately hard: a system that optimises well but
breaks semantics scores zero, and so does one that repairs well but regresses gas.
None of the four baselines can report it, because none measures all three quantities.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field


@dataclass
class ContractResult:
    name: str
    compiled: bool = False
    tests_passed: bool = False

    deploy_gas_before: int | None = None
    deploy_gas_after: int | None = None
    runtime_gas_before: int | None = None
    runtime_gas_after: int | None = None

    findings_before: int = 0
    findings_after: int = 0
    high_med_before: int = 0
    high_med_after: int = 0
    targeted_detectors: list[str] = field(default_factory=list)
    targeted_resolved: list[str] = field(default_factory=list)

    equivalence_mode: str = "STRICT"
    equivalence_verified: bool = False
    equivalence_tier: str | None = None
    adversarial_divergent: bool | None = None

    rounds: int = 0
    stop_reason: str = ""
    tokens: int = 0
    usd_cost: float = 0.0
    wall_clock_s: float = 0.0

    # ------------------------------------------------------------------ derived
    @property
    def deploy_ratio(self) -> float | None:
        if not self.deploy_gas_before:
            return None
        return (self.deploy_gas_before - (self.deploy_gas_after or 0)) / self.deploy_gas_before

    @property
    def runtime_ratio(self) -> float | None:
        if not self.runtime_gas_before:
            return None
        return (self.runtime_gas_before - (self.runtime_gas_after or 0)) / self.runtime_gas_before

    @property
    def gas_improved(self) -> bool:
        return (self.runtime_ratio or 0) > 0 or (self.deploy_ratio or 0) > 0

    @property
    def security_improved(self) -> bool:
        return self.high_med_after < self.high_med_before

    @property
    def no_regression(self) -> bool:
        return self.high_med_after <= self.high_med_before

    @property
    def joint_success(self) -> bool:
        """The headline criterion. All three at once, or it does not count."""
        return (self.gas_improved
                and self.no_regression
                and self.equivalence_verified
                and self.compiled)


@dataclass
class Metrics:
    n: int = 0
    cpr: float = 0.0        # Compilation Pass Rate            (SCPatcher)
    err: float = 0.0        # Effective Repair Rate            (SCPatcher)
    orr: float = 0.0        # Overall Repair Rate              (SCPatcher)
    mean_deploy_ratio: float = 0.0     # (GasAgent)
    mean_runtime_ratio: float = 0.0    # new: GasAgent reports deployment only
    optimized_share: float = 0.0
    regression_share: float = 0.0
    sepr: float = 0.0       # new
    cepr: float = 0.0       # new
    jor: float = 0.0        # new -- headline
    t3_share: float = 0.0   # share verified at the symbolic tier
    mean_rounds: float = 0.0
    mean_tokens: float = 0.0
    mean_usd: float = 0.0

    def as_row(self) -> dict:
        return self.__dict__.copy()


def aggregate(results: list[ContractResult]) -> Metrics:
    m = Metrics(n=len(results))
    if not results:
        return m

    compiled = [r for r in results if r.compiled]
    m.cpr = len(compiled) / len(results)

    repairs = [r for r in results if r.targeted_detectors]
    if repairs:
        fixed = [r for r in repairs
                 if set(r.targeted_detectors) <= set(r.targeted_resolved)]
        comp_repairs = [r for r in repairs if r.compiled]
        m.err = len(fixed) / len(comp_repairs) if comp_repairs else 0.0
        m.orr = len(fixed) / len(repairs)

    dr = [r.deploy_ratio for r in results if r.deploy_ratio is not None]
    rr = [r.runtime_ratio for r in results if r.runtime_ratio is not None]
    m.mean_deploy_ratio = statistics.mean(dr) if dr else 0.0
    m.mean_runtime_ratio = statistics.mean(rr) if rr else 0.0

    m.optimized_share = sum(r.gas_improved for r in results) / len(results)
    m.regression_share = sum(not r.no_regression for r in results) / len(results)

    strict = [r for r in results if r.equivalence_mode == "STRICT"]
    cond = [r for r in results if r.equivalence_mode == "CONDITIONAL"]
    m.sepr = (sum(r.equivalence_verified for r in strict) / len(strict)) if strict else 0.0
    m.cepr = (sum(r.equivalence_verified and bool(r.adversarial_divergent)
                  for r in cond) / len(cond)) if cond else 0.0

    m.jor = sum(r.joint_success for r in results) / len(results)
    m.t3_share = sum(r.equivalence_tier == "T3_SYMBOLIC" for r in results) / len(results)
    m.mean_rounds = statistics.mean(r.rounds for r in results)
    m.mean_tokens = statistics.mean(r.tokens for r in results)
    m.mean_usd = statistics.mean(r.usd_cost for r in results)
    return m


# ------------------------------------------------------------------ ablations
ABLATIONS = {
    "full":            "complete SolSmith",
    "no_kg":           "flat RAG over pattern text, no graph -- isolates the KG itself",
    "no_constraints":  "cosine retrieval without REQUIRES filtering -- the GasAgent-style"
                       " retrieval baseline",
    "no_safety_edges": "keep MAY_VIOLATE out of retrieval; catch damage post-hoc instead"
                       " -- isolates the gas/security tension modelling",
    "no_planner":      "apply candidates greedily by score, ignore CONFLICTS_WITH --"
                       " isolates joint planning",
    "no_outer_loop":   "compile + tests only, no equivalence check -- reproduces the"
                       " correctness guarantee prior work actually offers",
    "no_symbolic":     "T1+T2 only -- isolates the value of tier 3",
    "no_feedback":     "never write FAILED_IN edges -- isolates self-improvement",
}

BASELINES = {
    "raw_llm":          "single-pass generation, no tools",
    "self_refine":      "iterative self-critique, no external validation",
    "scpatcher_repro":  "KG-RAG repair, Slither-only verification",
    "gasagent_repro":   "flat pattern library, post-hoc audit, deployment gas",
    "solagent_repro":   "Forge inner loop + Slither outer loop, no KG",
    "sequential":       "gasagent_repro then scpatcher_repro, pipelined. THE KEY BASELINE:"
                        " if running the two tasks in sequence were sufficient, the joint"
                        " formulation would be unnecessary. Expect the repair pass to undo"
                        " optimizations and the optimization pass to reintroduce findings.",
}
