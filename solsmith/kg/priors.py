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

DEFAULT_PATH = Path(".ess-priors.json")


@dataclass
class PatternPrior:
    pattern_id: str
    runtime_deltas: list[int] = field(default_factory=list)   # signed; negative == saved
    deploy_deltas: list[int] = field(default_factory=list)
    solc_version: str = ""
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
        """Same shape as `ConstrainedRetriever.empirical_saving_score`.

        Sign-flipped so a saving is positive, damped by `log1p(n)` so one lucky
        measurement does not outrank a pattern with a consistent record, and weighted
        double on a compiler-line match for the reason the graph query does it: a
        rewrite's payoff is version sensitive.
        """
        if not self.runtime_deltas:
            return 0.0, 0
        weight = 2.0 if (self.solc_version and solc
                         and self.solc_version.startswith(solc.rsplit(".", 1)[0])) else 1.0
        return -self.median_runtime() * math.log1p(self.n) * weight, self.n


class PriorSet(dict):
    """`pattern_id -> PatternPrior`, with JSON round-tripping."""

    @classmethod
    def load(cls, path: Path | str = DEFAULT_PATH) -> "PriorSet":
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
        if deploy_delta is not None:
            prior.deploy_deltas.append(int(deploy_delta))
        prior.solc_version = solc or prior.solc_version
        prior.source = source or prior.source

    def score(self, pattern_id: str, solc: str) -> tuple[float, int]:
        prior = self.get(pattern_id)
        return prior.score(solc) if prior else (0.0, 0)
