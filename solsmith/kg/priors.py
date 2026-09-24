"""Measured seed priors for the Empirical Saving Score.

The cold-start problem is real and was visible the first time the analyser ran: with no
`Instance` evidence every gas pattern scores exactly 0, so `PatchPlanner` picks repairs
at *every* alpha, including alpha=1.0 where all weight is supposed to be on gas. The
README states the two ways out and prefers seed priors, because they are still
*measured* -- just measured up front on a calibration corpus -- rather than optimistic
guesses that reintroduce the unverified-saving problem the design exists to avoid.

This module is the portable half of that. `scripts/calibrate_ess.py` produces a JSON of
per-pattern measured medians; the retriever reads it when no graph is attached. The
numbers are identical either way: the same `forge snapshot` deltas, gated on the same
equivalence check. Only the storage differs, and requiring a database to answer "what
has this pattern been measured to save" would make the calibration impossible to
reproduce on a machine without one.

A prior is only written for a pattern whose calibration round passed its equivalence
check, so `equivalence_verified` means the same thing here as on an `Instance` node.
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..paths import ESS_PRIORS

DEFAULT_PATH = ESS_PRIORS


@dataclass
class PatternPrior:
    pattern_id: str
    runtime_deltas: list[int] = field(default_factory=list)   # signed; negative == saved
    deploy_deltas: list[int] = field(default_factory=list)
    # One compiler version *per observation*, mirroring `Instance.solc_version` on the
    # graph. A single version for the whole prior would make the version weighting below
    # unreachable: it duplicates matched observations, and duplicating all of them
    # equally never moves the median.
    solc_versions: list[str] = field(default_factory=list)
    solc_version: str = ""                                    # most recent, for display
    source: str = ""                                          # corpus this came from

    @property
    def n(self) -> int:
        return len(self.runtime_deltas)

    def median_runtime(self) -> float:
        if not self.runtime_deltas:
            return 0.0
        xs = sorted(self.runtime_deltas)
        return float(xs[len(xs) // 2])

    def score(self, solc: str) -> tuple[float, int]:
        """Must reproduce `ConstrainedRetriever.empirical_saving_score` exactly.

        Sign-flipped so a saving is positive, damped by `log1p(n)` so one lucky
        measurement does not outrank a pattern with a consistent record, and
        version-matched evidence weighted double.

        The weighting is a *weighted median*: matching observations are duplicated
        before the median is taken, which is what the graph query does. Multiplying the
        finished score by 2 instead is a different and wrong operation -- it inflates the
        magnitude of the estimate rather than shifting which observation sits in the
        middle, and it made the same evidence score 260.6 through this path and 130.3
        through the graph. Where all evidence shares one compiler line the weighting is
        correctly a no-op.
        """
        if not self.runtime_deltas:
            return 0.0, 0
        line = solc.rsplit(".", 1)[0] if solc else ""
        versions = self.solc_versions or [self.solc_version] * self.n
        weighted: list[float] = []
        for delta, version in zip(self.runtime_deltas, versions):
            weight = 2 if (line and version and version.startswith(line)) else 1
            weighted.extend([-float(delta)] * weight)
        weighted.sort()
        return weighted[len(weighted) // 2] * math.log1p(self.n), self.n


class PriorSet(dict):
    """`pattern_id -> PatternPrior`, with JSON round-tripping."""

    @classmethod
    def load(cls, path: Path | str = DEFAULT_PATH) -> PriorSet:
        path = Path(path)
        if not path.exists():
            return cls()
        raw = json.loads(path.read_text())
        return cls({k: PatternPrior(**v) for k, v in raw.items()})

    def save(self, path: Path | str = DEFAULT_PATH) -> Path:
        path = Path(path)
        path.write_text(json.dumps({k: asdict(v) for k, v in self.items()}, indent=2))
        return path

    def record(self, pattern_id: str, runtime_delta: int | None,
               deploy_delta: int | None, solc: str, source: str = "") -> None:
        prior = self.setdefault(pattern_id, PatternPrior(pattern_id=pattern_id))
        if runtime_delta is not None:
            prior.runtime_deltas.append(int(runtime_delta))
            prior.solc_versions.append(solc or "")
        if deploy_delta is not None:
            prior.deploy_deltas.append(int(deploy_delta))
        prior.solc_version = solc or prior.solc_version
        prior.source = source or prior.source

    @classmethod
    def from_graph(cls, store) -> PriorSet:
        """Rebuild the whole prior set from the graph's measured evidence.

        This file is a *mirror*, not a second source of truth: the planner reads the
        graph when a database is reachable and this file when it is not, and the two must
        score the same evidence identically. `optimise` writes an `Instance` for every
        accepted round, so the mirror goes stale on its own with ordinary use, and a
        stale mirror does not announce itself -- it just quietly answers a different
        number on the machines that have no Neo4j.

        Rebuilt rather than merged: appending would double-count every observation on a
        second run, and the graph already deduplicates by `Instance.id`.
        """
        priors = cls()
        for row in store.evidence():
            priors.record(row["pattern_id"], row.get("runtime_delta"),
                          row.get("deploy_delta"), row.get("solc_version") or "",
                          source=row.get("source_repo") or "")
        return priors

    def score(self, pattern_id: str, solc: str) -> tuple[float, int]:
        prior = self.get(pattern_id)
        return prior.score(solc) if prior else (0.0, 0)
