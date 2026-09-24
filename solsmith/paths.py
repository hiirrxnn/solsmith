"""Where the repository's data files live, anchored to the checkout, not the cwd.

Every one of these used to be a bare relative path -- `Path(".kgindex")`,
`".ess-priors.json"` -- which resolves against whatever directory the process was started
in. From the repo root that is correct, which is where every experiment and every test
ran, so nothing ever failed. From anywhere else each one degraded without a word:

* no `.kgindex`, so code RAG was skipped and the "retrieved" panel came back thinner;
* no `.ess-priors.json`, so `PriorSet.load` returned an empty set, every gas pattern
  scored zero, and the planner picked repairs at every alpha -- the gas/security trade-off
  the thesis is about, switched off by the working directory;
* no `.model-prices.json`, so a priced model read as unpriced.

`solsmith serve` started from a home directory hit the first two. `web/server.py` had
already anchored `fixtures/` for exactly this reason and left the two paths beside it
relative. One module now, so the next data file is anchored by default rather than by
whoever notices.
"""
from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

KG_INDEX = REPO / ".kgindex"
ESS_PRIORS = REPO / ".ess-priors.json"
MODEL_PRICES = REPO / ".model-prices.json"
FIXTURES = REPO / "fixtures"

# Held by `run_ablation.py --graph` for the duration of a feedback sweep; see
# `graph_experiment_running`.
GRAPH_EXPERIMENT_LOCK = REPO / "workdir" / "graph-experiment.lock"


def graph_experiment_running() -> str | None:
    """The sweep holding the graph, or None if nobody is.

    A feedback ablation reads and writes `FAILED_IN` edges in the live graph for hours,
    and the demo server writes the same edges on every run it serves. One demo in the
    middle of a sweep would become part of the measurement with nothing to show it. The
    sweep holds this lock; the server declines the graph while it is held.

    A lock whose process has died is ignored rather than honoured forever -- a crashed
    sweep must not leave the demo permanently on the local index.
    """
    import os

    try:
        pid_text, _, what = GRAPH_EXPERIMENT_LOCK.read_text().partition(" ")
        os.kill(int(pid_text), 0)
    except (OSError, ValueError):
        return None
    return what.strip() or "a graph experiment"

