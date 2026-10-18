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

import hashlib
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
    # Entrypoints an ordinary user is served by on the original and refused by on the
    # patch. Their probe gas is left out above: a refusal is cheap, not a saving.
    refused: list[str] = field(default_factory=list)
    # Probes that hit the block gas limit on one side only: a fuzzed input ran out of gas,
    # so the reading measures the limit, not the patch. Excluded like `refused`.
    exhausted: list[str] = field(default_factory=list)

    @property
    def improved(self) -> bool:
        return (self.runtime_delta or 0) < 0 or (self.deploy_delta or 0) < 0

    def summary(self) -> str:
        d = f"deploy={self.deploy_delta:+d}" if self.deploy_delta is not None else "deploy=n/a"
        r = f"runtime={self.runtime_delta:+d}" if self.runtime_delta is not None else "runtime=n/a"
        refused = f" refused={','.join(self.refused)}" if self.refused else ""
        if self.exhausted:
            refused += f" exhausted={','.join(self.exhausted)}"
        return (f"{d} {r} total={self.total_delta:+d} "
                f"affected={self.n_affected}/{len(self.per_function)} "
                f"regressions={len(self.regressions)}{refused}")


EXHAUSTED_GAS = 15_000_000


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

    # A function the original serves and the patch refuses: its probe gas fell because
    # the call now reverts early. Counting that as a saving is how a lock-out once read
    # as -5,500 gas. Overloads share a probe-test name, so a refusal of any of them
    # excludes the name -- conservative, never a saving that is not there.
    gd.refused = sorted({fn.rsplit("_", 1)[0] if fn.rsplit("_", 1)[-1].isdigit() else fn
                         for fn, ok in before.served.items()
                         if ok and after.served.get(fn) is False})
    shared = set(before.gas_per_function) & set(after.gas_per_function)
    shared = {t for t in shared if _probe_fn(t) not in gd.refused}
    # A probe whose median crossed half the 30M block limit (scaffold.py) on one side
    # only: some fuzzed input -- a long array, a precompile that burns what it is
    # forwarded -- ran out of gas. Three LLM repairs of `airdrop.transfer(..., address[]
    # _tos, ...)` read +29.3M runtime that way, swamping every real saving in the arm.
    gd.exhausted = sorted(t for t in shared
                          if (before.gas_per_function[t] > EXHAUSTED_GAS)
                          != (after.gas_per_function[t] > EXHAUSTED_GAS))
    shared -= set(gd.exhausted)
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


def _probe_fn(test_name: str) -> str | None:
    """`Contract:testGas_withdraw(uint256)` -> `withdraw`; None for any other test."""
    name = test_name.rsplit(":", 1)[-1]
    if not name.startswith("testGas_"):
        return None
    return name[len("testGas_"):].split("(")[0]


def instance_id(pattern_id: str, code_before: str, code_after: str) -> str:
    """A content address for one observation, stable across processes.

    `add_instance` does `MERGE (i:Instance {id:$id})`, so this id is the deduplication
    key: the same rewrite measured twice must be one node, updated. It was built from
    Python's `hash()`, which is seeded per process (PEP 456) -- so the identical
    before/after pair produced a different id on every run and, with `--jobs N`, a
    different one per worker inside a single run.

    Nothing merged. Every re-run appended a fresh copy of the same evidence, and
    `empirical_saving_score` both counts those rows and damps by `log1p(len(rows))` --
    so the Empirical Saving Score grew with how many times the experiment had been run
    rather than with how much had been measured. That is precisely the quantity
    docs/BUILD_ORDER.md step 7 still has to show converges.

    Latent for every committed figure, because no corpus run attaches a graph. Live for
    the experiment that has not been run yet, which is why it is worth fixing now.
    """
    digest = hashlib.blake2b(
        f"{code_before}\x00{code_after}".encode(), digest_size=8).hexdigest()
    return f"{pattern_id}:{digest}"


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
            id=instance_id(pid, code_before, code_after),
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
