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

    # "" until a round actually established a mode. Defaulting to "STRICT" put every
    # contract whose rounds were all *rejected* into SEPR's denominator as a failed
    # strict check -- so the rate for the thesis's own strict-equivalence relation was
    # depressed by contracts that never ran one.
    equivalence_mode: str = ""
    equivalence_verified: bool = False
    equivalence_tier: str | None = None
    adversarial_divergent: bool | None = None

    rounds: int = 0
    stop_reason: str = ""
    tokens: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    # None means "not priced", which is not the same as free. Nothing set this field at
    # all until RQ6 needed it, so every Pareto sweep row reported a cost of $0.00 for
    # every alpha -- a number that looks measured and was not.
    usd_cost: float | None = None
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
    # `None` where the denominator is empty, and that is not pedantry. A rate over zero
    # rounds printed as `0.0` says "every repair failed" when the truth is "no repair was
    # attempted" -- and on the bench sweep it printed `sepr = 0.0`, which reads as the
    # thesis's own strict-equivalence relation never once holding. Same defect as
    # `usd_cost`: a permissive default turning a missing measurement into a damning one.
    err: float | None = None        # Effective Repair Rate    (SCPatcher)
    orr: float | None = None        # Overall Repair Rate      (SCPatcher)
    # `None` where no contract produced a gas ratio at all, which is a different fact
    # from every contract measuring no change -- and `+0.0000%` is how the second one
    # prints, so the two were indistinguishable in the RQ5 table. Same distinction
    # `orr`, `sepr` and `mean_usd` already make.
    mean_deploy_ratio: float | None = 0.0     # (GasAgent)
    mean_runtime_ratio: float | None = 0.0    # new: GasAgent reports deployment only
    optimized_share: float = 0.0
    regression_share: float = 0.0
    sepr: float | None = None       # new; None when no STRICT round ran
    cepr: float | None = None       # new; None when no CONDITIONAL round ran
    jor: float = 0.0        # new -- headline
    t3_share: float = 0.0   # share verified at the symbolic tier
    mean_rounds: float = 0.0
    mean_tokens: float = 0.0
    mean_usd: float | None = None      # None when any contract's model is unpriced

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
        m.err = len(fixed) / len(comp_repairs) if comp_repairs else None
        m.orr = len(fixed) / len(repairs)

    dr = [r.deploy_ratio for r in results if r.deploy_ratio is not None]
    rr = [r.runtime_ratio for r in results if r.runtime_ratio is not None]
    m.mean_deploy_ratio = statistics.mean(dr) if dr else None
    m.mean_runtime_ratio = statistics.mean(rr) if rr else None

    m.optimized_share = sum(r.gas_improved for r in results) / len(results)
    m.regression_share = sum(not r.no_regression for r in results) / len(results)

    strict = [r for r in results if r.equivalence_mode == "STRICT"]
    cond = [r for r in results if r.equivalence_mode == "CONDITIONAL"]
    m.sepr = (sum(r.equivalence_verified for r in strict) / len(strict)) if strict else None
    m.cepr = (sum(r.equivalence_verified and bool(r.adversarial_divergent)
                  for r in cond) / len(cond)) if cond else None

    m.jor = sum(r.joint_success for r in results) / len(results)
    m.t3_share = sum(r.equivalence_tier == "T3_SYMBOLIC" for r in results) / len(results)
    m.mean_rounds = statistics.mean(r.rounds for r in results)
    m.mean_tokens = statistics.mean(r.tokens for r in results)
    # One unpriced contract makes the mean unknowable, and averaging over the rest would
    # quietly report the cost of a subset as the cost of the run.
    costs = [r.usd_cost for r in results]
    m.mean_usd = (None if any(c is None for c in costs)
                  else statistics.mean(c for c in costs if c is not None))
    return m


# ------------------------------------------------------------------ ablations
# The arms themselves live in `eval/ablation.py`, which is what threads them through the
# pipeline. Re-exported here because this is where the reader looking for "how is this
# evaluated" arrives, and two copies of the list would drift.
from .ablation import ABLATIONS, Ablation  # noqa: F401


@dataclass(frozen=True)
class Baseline:
    """One comparison arm, and whether anything runs it.

    This was a dict of English descriptions naming six baselines, of which zero were
    implemented under those names -- `scripts/run_baseline.py` runs five differently
    named arms. A reader had no way to tell which of the six existed, and the list read
    as a claim that all of them did. Same failure as `ABLATIONS`, which was a registry
    of seven arms with no runner: see `eval/ablation.py`.

    `status` is checked by `tests/test_baseline_registry.py`, so an arm cannot be marked
    implemented while pointing at a command that does not exist.
    """

    name: str
    description: str
    status: str            # "implemented" | "planned"
    where: str = ""        # the command that runs it, when one does


BASELINES: dict[str, Baseline] = {
    "sequential": Baseline(
        "sequential",
        "gasagent_repro then scpatcher_repro, pipelined. THE KEY BASELINE: if running"
        " the two tasks in sequence were sufficient, the joint formulation would be"
        " unnecessary. Implemented as the `gas_first` / `vuln_first` arms, in both"
        " orders, plus their `_guarded` variants -- and both faithful orders ship a"
        " broken contract while Slither reports success in every arm (RQ2).",
        status="implemented",
        where="scripts/run_baseline.py --project bench/staking --contract Staking"),
    "no_safety_edges": Baseline(
        "no_safety_edges",
        "the same five arms with MAY_VIOLATE withheld from retrieval, which is what"
        " prior systems have. Also reachable as an RQ4b ablation over a corpus.",
        status="implemented",
        where="scripts/run_ablation.py --arms full,no_safety_edges"),
    "raw_llm": Baseline(
        "raw_llm",
        "single-pass generation, no tools. The model alone: no plan, no pattern library,"
        " no preconditions, no KG references, no verifier feedback. Everything after the"
        " patch is identical to the full system -- same target selection, same harness,"
        " same tiered oracle -- so the arm varies exactly one thing.",
        status="implemented",
        where="scripts/run_corpus.py --patcher raw_llm"),
    "self_refine": Baseline(
        "self_refine",
        "iterative self-critique, no external validation. The critique comes from the"
        " model reading its own output, with no compiler, fuzzer or analyser -- which is"
        " what separates it from this project's outer loop, where `refine` is handed a"
        " real rejection and a real counterexample. Isolates the value of grounding the"
        " iteration in evidence rather than the value of iterating.",
        status="implemented",
        where="scripts/run_corpus.py --patcher self_refine"),
    "scpatcher_repro": Baseline(
        "scpatcher_repro",
        "KG-RAG repair, Slither-only verification. The verification half is measured"
        " already -- `no_outer_loop` accepts on exactly what a detector-based verifier"
        " accepts on -- but their retrieval is not reproduced.",
        status="planned"),
    "gasagent_repro": Baseline(
        "gasagent_repro",
        "flat pattern library, post-hoc audit, deployment gas. Needs their 100-contract"
        " set, which is not in hand.",
        status="planned"),
    "solagent_repro": Baseline(
        "solagent_repro", "Forge inner loop + Slither outer loop, no KG",
        status="planned"),
}


def implemented_baselines() -> dict[str, Baseline]:
    return {k: b for k, b in BASELINES.items() if b.status == "implemented"}
