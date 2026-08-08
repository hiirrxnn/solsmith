"""Gas measurement and evidence feedback into the KG.

Every ESS value in the graph traces back to a `forge snapshot` run recorded here.
Two departures from prior practice worth stating in the thesis:

  * GasAgent reports *deployment* gas only, noting runtime "often exhibits similar
    trends". It does not, for the packing family in particular: struct packing reliably
    lowers deployment cost while raising runtime cost when the packed fields are touched
    in separate transactions. We record both and rank on runtime.

  * No evidence is written unless the accompanying equivalence check concluded. An
    unverified saving is not a saving.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field

from ..kg.schema import Instance
from ..kg.store import GraphStore
from ..verify.forge import ForgeFeedback


@dataclass
class GasDelta:
    deploy_delta: int | None = None
    runtime_delta: int | None = None
    per_function: dict[str, int] = field(default_factory=dict)   # signed, negative == saved
    regressions: dict[str, int] = field(default_factory=dict)
    total_delta: int = 0          # summed over every test in the suite
    n_affected: int = 0           # tests whose gas actually moved

    @property
    def improved(self) -> bool:
        return (self.runtime_delta or 0) < 0 or (self.deploy_delta or 0) < 0

    def summary(self) -> str:
        d = f"deploy={self.deploy_delta:+d}" if self.deploy_delta is not None else "deploy=n/a"
        r = f"runtime={self.runtime_delta:+d}" if self.runtime_delta is not None else "runtime=n/a"
        return (f"{d} {r} total={self.total_delta:+d} "
                f"affected={self.n_affected}/{len(self.per_function)} "
                f"regressions={len(self.regressions)}")


def measure_delta(before: ForgeFeedback, after: ForgeFeedback) -> GasDelta:
    """Signed per-test gas deltas plus the summary statistics used for ranking.

    `runtime_delta` is the median over **affected** tests only -- those whose gas
    actually moved. Taking it over the whole suite, as this did originally, makes the
    metric structurally blind: a patch to one function leaves most of the author's tests
    untouched, so the median of the full column is 0 whatever the patch achieved. On the
    Vault fixture, caching a repeated SLOAD measured -188 on both tests that reach the
    cached path and +12 on the early-return path, yet the all-tests median was exactly
    0 -- and `improved` being False on that reading, the dual loop rejects a correct
    optimization as a GAS_REGRESSION.

    `total_delta` is kept alongside because the median deliberately discards magnitude:
    a saving of 188 on one hot test and one of 12 on a cold test read identically once
    you take a median, and which of those matters depends on the workload.
    """
    gd = GasDelta()
    if before.deploy_gas is not None and after.deploy_gas is not None:
        gd.deploy_delta = after.deploy_gas - before.deploy_gas

    shared = set(before.gas_per_function) & set(after.gas_per_function)
    for fn in shared:
        d = after.gas_per_function[fn] - before.gas_per_function[fn]
        gd.per_function[fn] = d
        if d > 0:
            gd.regressions[fn] = d

    affected = [d for d in gd.per_function.values() if d != 0]
    gd.n_affected = len(affected)
    gd.total_delta = sum(gd.per_function.values())
    if affected:
        gd.runtime_delta = int(statistics.median(affected))
    elif gd.per_function:
        gd.runtime_delta = 0        # measured, and genuinely unchanged
    return gd


def feed_evidence(store: GraphStore, pattern_ids: list[str], delta: GasDelta,
                  code_before: str, code_after: str, solc: str,
                  equivalence_verified: bool, equivalence_tier: str | None,
                  source_repo: str | None = None) -> None:
    """Write measured outcomes back as `Instance -[:EVIDENCE_FOR]-> Pattern`.

    With several patterns applied in one round the observed delta is a joint effect and
    cannot be attributed cleanly. Two options, both defensible, and the choice belongs
    in the evaluation chapter:
      (a) attribute the joint delta to every pattern (biased, cheap) -- current default;
      (b) run a leave-one-out ablation per round (unbiased, |plan|x the measurement
          cost) -- enabled by scripts/run_pipeline.py --attribution=loo.
    """
    if not equivalence_verified:
        return
    for pid in pattern_ids:
        store.add_instance(Instance(
            id=f"{pid}:{abs(hash((code_before, code_after))) & 0xFFFFFFFF:08x}",
            pattern_id=pid,
            code_before=code_before,
            code_after=code_after,
            solc_version=solc,
            deploy_delta=delta.deploy_delta,
            runtime_delta=delta.runtime_delta,
            equivalence_verified=True,
            equivalence_tier=equivalence_tier,
            source_repo=source_repo,
        ))
