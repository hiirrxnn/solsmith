"""Attaching a knowledge graph must not discard the measured ESS priors.

`empirical_saving_score` consults `.ess-priors.json` only on the `store is None` branch.
With a store attached it queries the graph and, finding no `EVIDENCE_FOR` edges, returns
`(0.0, 0)` -- so following the README and running with `--neo4j` *removes* the measured
evidence instead of adding to it. `cli._load_priors` even names the consequence in its
docstring: "without them every gas pattern scores 0 on a fresh graph and the planner
picks repairs at every alpha". The priors were added to fix exactly that, and the branch
that needed them could not see them.

A fresh graph is the normal state: `scripts/build_kg.py` seeds patterns, preconditions
and properties, and the `Instance` layer only fills in as verified repairs are measured
back into it. So the degraded path is the one a new user takes.

Measured against the committed priors, two of sixteen patterns lose their score --
`vuln.cei_reorder` and, the one that matters, `gas.storage_to_memory_cache` at
`(121.99, 3)`. That is the only gas pattern in the library with real measured evidence,
and RQ4b found it is also the only one that rewrites anything on this corpus (2 of 156
functions). Zeroing it is not a rounding difference in the planner's input; it is the
gas half of the objective going quiet.

No committed artefact moves: every corpus run so far passed `store=None`, because
`run_corpus.py` never builds one. Latent for the results, live for the documented
workflow.

The stub below stands in for Neo4j deliberately. The behaviour under test is "what
happens when the query comes back empty", which is a property of the fallback and not of
the database, and a test that needs a running server is a test that gets skipped.
"""
from __future__ import annotations

import contextlib
from pathlib import Path

import pytest

from solsmith.kg.patterns import load_patterns, load_preconditions
from solsmith.kg.priors import DEFAULT_PATH, PriorSet
from solsmith.retrieval.retriever import ConstrainedRetriever

SOLC = "0.4.26"


class _EmptyGraph:
    """A store whose evidence query returns nothing -- i.e. a freshly seeded graph."""

    def __init__(self, rows: list[dict] | None = None):
        self.rows = rows or []
        self.queried = 0

    @contextlib.contextmanager
    def session(self):
        outer = self

        class _S:
            def run(self, *_a, **_kw):
                outer.queried += 1

                class _R:
                    @staticmethod
                    def data():
                        return outer.rows
                return _R()
        yield _S()


def _priors() -> PriorSet:
    path = Path(DEFAULT_PATH)
    if not path.exists():                                       # pragma: no cover
        pytest.skip("no calibrated priors committed")
    return PriorSet.load(path)


def _retriever(store, priors):
    return ConstrainedRetriever(store, load_patterns(), load_preconditions(), priors=priors)


def test_a_graph_with_no_evidence_still_uses_the_priors():
    priors = _priors()
    without = _retriever(None, priors)
    with_graph = _retriever(_EmptyGraph(), priors)
    for pid in ("gas.storage_to_memory_cache", "vuln.cei_reorder"):
        assert with_graph.empirical_saving_score(pid, SOLC) == \
            without.empirical_saving_score(pid, SOLC), pid


def test_the_pattern_that_actually_rewrites_keeps_its_measured_saving():
    """Named on its own because it is the one with consequences."""
    score, n = _retriever(_EmptyGraph(), _priors()).empirical_saving_score(
        "gas.storage_to_memory_cache", SOLC)
    assert n > 0 and score > 0, (
        "the only gas pattern with measured evidence scored zero with a graph attached")


def test_the_graph_is_still_consulted_first():
    """The fallback must not become a bypass: evidence in the graph has to win, or
    measuring repairs back into it would change nothing."""
    graph = _EmptyGraph(rows=[{"d": -500, "v": SOLC}, {"d": -400, "v": SOLC}])
    r = _retriever(graph, _priors())
    score, n = r.empirical_saving_score("gas.storage_to_memory_cache", SOLC)
    assert graph.queried == 1
    assert n == 2, "the graph had evidence and the priors answered instead"
    assert score > 0


def test_rows_that_carry_no_delta_fall_back_too():
    """The second give-up point. Evidence rows exist but every `runtime_delta` is null --
    an Instance recorded before its gas measurement landed -- and the original code
    returned `(0.0, 0)` from there as well."""
    r = _retriever(_EmptyGraph(rows=[{"d": None, "v": SOLC}]), _priors())
    assert r.empirical_saving_score("gas.storage_to_memory_cache", SOLC)[1] > 0


def test_without_priors_an_empty_graph_is_still_zero():
    """The control: the fallback is to the priors, not to an invented number."""
    r = _retriever(_EmptyGraph(), None)
    assert r.empirical_saving_score("gas.storage_to_memory_cache", SOLC) == (0.0, 0)


# ----------------------------------------------------- the mirror must not shrink

def test_sync_priors_refuses_to_replace_evidence_with_less_of_it():
    """Following the documented fix on a fresh graph would have degraded a measurement.

    `sync_priors.py --check` fails whenever the graph and `.ess-priors.json` disagree, and
    the remedy the docstring gives is to run the same script, which writes graph -> file.
    On a machine whose Neo4j was created after the priors were committed -- which is every
    machine that has just followed the setup -- that replaces evidence with less of it. Here
    it would take `gas.storage_to_memory_cache` from 3 observations to 2: the only pattern in
    the library with a real measured saving, and the one whose loss makes the gas half of the
    objective go quiet.

    The refusal names `calibrate_ess.py --neo4j` as the fix, because the graph being behind
    is the ordinary cause and re-deriving the file from it is the wrong direction.
    """
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    committed = root / ".ess-priors.json"
    if not committed.exists():                                  # pragma: no cover
        pytest.skip("no committed priors in this checkout")

    before = committed.read_bytes()
    proc = subprocess.run(
        [sys.executable, str(root / "scripts" / "sync_priors.py"), "--out", str(committed),
         "--check"],
        capture_output=True, text=True, cwd=root, check=False)

    # 0 in sync, 1 the graph is ahead (drift through use -- what the check is for),
    # 2 the graph is *behind*, meaning it is not the graph these priors came from. The
    # third code exists so `e2e.sh` can skip an environment mismatch while still failing
    # on real drift; without it a fresh database makes the suite red and teaches everyone
    # to ignore it. This test pinned `(0, 1)` and caught the new code immediately, which
    # is the check working rather than the change being wrong.
    assert proc.returncode in (0, 1, 2), proc.stderr[-400:]
    if proc.returncode == 2:
        assert "not the graph these priors came from" in proc.stderr
    # Whatever it concluded, `--check` must never write.
    assert committed.read_bytes() == before, "--check modified the priors file"


def test_the_shrink_guard_is_opt_out_not_opt_in():
    """`--shrink` has to be the flag you reach for, not the default -- the whole point is
    that the destructive direction is the one the instructions send you down."""
    import inspect
    import sys
    from pathlib import Path as _P

    sys.path.insert(0, str(_P(__file__).resolve().parents[1] / "scripts"))
    import sync_priors

    src = inspect.getsource(sync_priors.main)
    assert "if lost and not args.shrink" in src, (
        "the guard must gate on the flag being absent")
