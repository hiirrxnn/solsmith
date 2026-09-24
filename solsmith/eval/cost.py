"""RQ6: what does a repair cost?

`Metrics.mean_usd` existed, was averaged, was printed in every row of the Pareto sweep,
and nothing ever set `ContractResult.usd_cost`. So the cost column read `0.0` for every
configuration -- not "unknown", but a specific and very attractive number. This is the
project's own recurring defect exactly: a permissive default turning a missing input into
a passing result (see the README's silent-measurement bugs).

Two changes fix it. Token counts are kept split, because prompt and completion tokens are
priced differently and a blended figure cannot be reconstructed afterwards. And an unknown
model yields `None` rather than zero, which propagates: `aggregate` reports `mean_usd =
None` if it cannot price even one contract, so an unpriced run says so instead of
reporting that repairs are free.

## Prices are configuration, not constants

Provider prices change, and a table baked into source is a number that silently rots --
the same failure in slower motion. So the table below is a *dated default* and any of it
can be overridden without touching code:

    SOLSMITH_MODEL_PRICES=my-prices.json   solsmith optimise ...

The file is `{"model-substring": {"prompt": <usd per 1M>, "completion": <usd per 1M>}}`.
Matching is by longest substring, so `gemini-flash-lite-latest` is priced by an entry for
`gemini-flash-lite` and a pinned snapshot id keeps working when the provider adds one.
Verify against the provider's pricing page before quoting a cost in the write-up; these
are recorded so a run is reproducible, not because they are authoritative.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from ..paths import MODEL_PRICES

# USD per 1,000,000 tokens. Recorded 2026-09-06 from each provider's public pricing page.
# Treat as a default to be overridden, not as a fact that stays true.
DEFAULT_PRICES: dict[str, dict[str, float]] = {
    "deepseek-chat":      {"prompt": 0.27,  "completion": 1.10},
    "deepseek-reasoner":  {"prompt": 0.55,  "completion": 2.19},
    "gemini-flash-lite":  {"prompt": 0.075, "completion": 0.30},
    "gemini-2.0-flash":   {"prompt": 0.10,  "completion": 0.40},
    "gpt-4o-mini":        {"prompt": 0.15,  "completion": 0.60},
}

PRICES_ENV = "SOLSMITH_MODEL_PRICES"
PRICES_FILE = str(MODEL_PRICES)


@dataclass(frozen=True)
class Price:
    model: str
    prompt_per_m: float
    completion_per_m: float

    def usd(self, prompt_tokens: int, completion_tokens: int) -> float:
        return (prompt_tokens * self.prompt_per_m
                + completion_tokens * self.completion_per_m) / 1_000_000


def _table() -> dict[str, dict[str, float]]:
    """Defaults, overlaid with whatever the operator supplied."""
    table = dict(DEFAULT_PRICES)
    path = Path(os.environ.get(PRICES_ENV, PRICES_FILE))
    if path.exists():
        try:
            loaded = json.loads(path.read_text())
        except (json.JSONDecodeError, OSError) as exc:
            # Loud, because the alternative is silently falling back to defaults and
            # reporting a cost computed from prices the operator thought they replaced.
            raise ValueError(f"{path}: could not read model prices ({exc})") from exc
        # JSON has no comments, so a leading underscore is the convention for the note
        # that tells the next reader when these numbers were checked. Skipping those
        # keys here means the file can document itself without a `_comment` entry ever
        # being mistaken for a model.
        table.update({k: v for k, v in loaded.items() if not k.startswith("_")})
    return table


def price_for(model: str) -> Price | None:
    """Longest matching substring, or None when the model is not in the table.

    None is a first-class answer here. A model nobody has priced has an *unknown* cost,
    and the one thing it certainly does not have is a cost of zero.
    """
    if not model:
        return None
    table = _table()
    hits = [k for k in table if k in model]
    if not hits:
        return None
    entry = table[max(hits, key=len)]
    return Price(model, float(entry["prompt"]), float(entry["completion"]))


def usd_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float | None:
    """Cost of one run, or None if the model has no price.

    A deterministic-patcher run spends no tokens at all and costs exactly zero; that is a
    measurement rather than a missing value, so it returns 0.0 even for an unpriced model.
    """
    if prompt_tokens == 0 and completion_tokens == 0:
        return 0.0
    p = price_for(model)
    return None if p is None else p.usd(prompt_tokens, completion_tokens)
