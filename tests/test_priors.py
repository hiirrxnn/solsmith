"""ESS seed priors — the portable half of the cold-start fix.

The pathology these exist to remove is concrete: on a fresh graph every gas pattern
scores exactly 0, so the planner's objective is flat in alpha and repairs win even at
alpha=1.0, where all weight is meant to be on gas.
"""
from __future__ import annotations

from solsmith.kg.priors import PatternPrior, PriorSet


def test_no_evidence_scores_zero():
    """The cold start itself: absent measurement, a pattern must not be ranked."""
    assert PriorSet().score("gas.anything", "0.8.20") == (0.0, 0)
    assert PatternPrior(pattern_id="p").score("0.8.20") == (0.0, 0)


def test_a_saving_scores_positive():
    """Deltas are signed negative for a saving; the score flips that."""
    p = PatternPrior(pattern_id="p", runtime_deltas=[-188], solc_version="0.8.35")
    score, n = p.score("0.8.35")
    assert score > 0 and n == 1


def test_a_regression_scores_negative():
    p = PatternPrior(pattern_id="p", runtime_deltas=[+120], solc_version="0.8.35")
    assert p.score("0.8.35")[0] < 0


def test_median_resists_a_single_outlier():
    p = PatternPrior(pattern_id="p", runtime_deltas=[-100, -110, -105, -9000])
    assert p.median_runtime() == -105


def test_more_evidence_ranks_above_less_at_equal_median():
    few = PatternPrior(pattern_id="a", runtime_deltas=[-200])
    many = PatternPrior(pattern_id="b", runtime_deltas=[-200] * 8)
    assert many.score("0.8.20")[0] > few.score("0.8.20")[0]


def test_version_weighting_is_a_weighted_median_not_a_multiplier():
    """Duplicating matched observations shifts *which* one sits in the middle; it does
    not scale the estimate. On single-version evidence that is correctly a no-op, and
    the score must equal what the graph query returns for the same evidence."""
    p = PatternPrior(pattern_id="p", runtime_deltas=[-200], solc_version="0.8.35")
    assert p.score("0.8.31")[0] == p.score("0.7.6")[0]


def test_version_weighting_bites_when_evidence_spans_compiler_lines():
    """Doubling the 0.8-line observations pulls the median toward them."""
    mixed = PatternPrior(pattern_id="p", runtime_deltas=[-300, -100, -100],
                         solc_versions=["0.8.35", "0.7.6", "0.7.6"])
    assert mixed.score("0.8.31")[0] != mixed.score("0.7.6")[0]


def test_versions_are_recorded_per_observation():
    s = PriorSet()
    s.record("gas.cache", -188, None, "0.8.35")
    s.record("gas.cache", -204, None, "0.7.6")
    assert s["gas.cache"].solc_versions == ["0.8.35", "0.7.6"]


def test_prior_score_matches_the_graph_query_formula():
    """Both paths must agree; they disagreed by 2x until the weighting was fixed."""
    import math
    p = PatternPrior(pattern_id="p", runtime_deltas=[-188], solc_version="0.8.35")
    assert p.score("0.8.35")[0] == 188.0 * math.log1p(1)


def test_record_accumulates_across_projects():
    s = PriorSet()
    s.record("gas.cache", -188, +400, "0.8.35", source="bench/vault")
    s.record("gas.cache", -204, +388, "0.8.35", source="bench/other")
    assert s["gas.cache"].n == 2
    assert s["gas.cache"].median_runtime() in (-188, -204)


def test_missing_deltas_are_not_recorded_as_zero():
    """`deploy_gas` legitimately returns None for an unbounded constructor; counting
    that as a measured 0 would invent evidence."""
    s = PriorSet()
    s.record("gas.cache", -188, None, "0.8.35")
    assert s["gas.cache"].deploy_deltas == []
    assert s["gas.cache"].runtime_deltas == [-188]


def test_priors_round_trip_through_json(tmp_path):
    s = PriorSet()
    s.record("gas.cache", -188, +400, "0.8.35", source="bench/vault")
    path = s.save(tmp_path / "p.json")
    back = PriorSet.load(path)
    assert back["gas.cache"].runtime_deltas == [-188]
    assert back.score("gas.cache", "0.8.35") == s.score("gas.cache", "0.8.35")


def test_loading_a_missing_file_is_empty_not_an_error():
    assert PriorSet.load("/nonexistent/priors.json") == {}


def test_retriever_uses_priors_when_there_is_no_graph():
    from solsmith.kg.patterns import load_patterns, load_preconditions
    from solsmith.retrieval.retriever import ConstrainedRetriever

    priors = PriorSet()
    priors.record("gas.storage_to_memory_cache", -188, +400, "0.8.35")
    r = ConstrainedRetriever(None, load_patterns(), load_preconditions(), priors=priors)

    scored, n = r.empirical_saving_score("gas.storage_to_memory_cache", "0.8.35")
    assert scored > 0 and n == 1
    assert r.empirical_saving_score("gas.unchecked_increment", "0.8.35") == (0.0, 0)


def test_retriever_without_priors_still_scores_zero():
    from solsmith.kg.patterns import load_patterns, load_preconditions
    from solsmith.retrieval.retriever import ConstrainedRetriever

    r = ConstrainedRetriever(None, load_patterns(), load_preconditions())
    assert r.empirical_saving_score("gas.storage_to_memory_cache", "0.8.35") == (0.0, 0)


# ─────────────────────────────────────────── the mirror must not drift

class _FakeStore:
    """Stands in for `GraphStore.evidence()` without a database."""

    def __init__(self, rows):
        self._rows = rows

    def evidence(self):
        return list(self._rows)


def _rows():
    return [
        {"pattern_id": "gas.x", "runtime_delta": -188, "deploy_delta": 400,
         "solc_version": "0.8.20", "source_repo": "bench/vault"},
        {"pattern_id": "gas.x", "runtime_delta": -88, "deploy_delta": 800,
         "solc_version": "0.8.35", "source_repo": "fixtures/Staking.sol"},
        {"pattern_id": "vuln.y", "runtime_delta": 0, "deploy_delta": 0,
         "solc_version": "0.8.20", "source_repo": "fixtures/Staking.sol"},
    ]


def test_the_mirror_reproduces_the_graphs_observations():
    from solsmith.kg.priors import PriorSet

    priors = PriorSet.from_graph(_FakeStore(_rows()))
    assert sorted(priors) == ["gas.x", "vuln.y"]
    assert priors["gas.x"].runtime_deltas == [-188, -88]
    assert priors["gas.x"].solc_versions == ["0.8.20", "0.8.35"]
    assert priors["vuln.y"].n == 1


def test_rebuilding_is_idempotent():
    """Merging instead of rebuilding would double every observation on a second sync."""
    from solsmith.kg.priors import PriorSet

    store = _FakeStore(_rows())
    once = PriorSet.from_graph(store)
    twice = PriorSet.from_graph(store)
    assert once["gas.x"].runtime_deltas == twice["gas.x"].runtime_deltas


def test_a_version_is_recorded_per_observation():
    """One version for the whole prior makes the weighting unreachable.

    The weighting duplicates *matching* observations before taking the median, so a
    prior that cannot tell its observations apart by version can never weight one.

    Matching is on the compiler *line*, not the patch release -- `0.8.20` and `0.8.35`
    are the same line and weighting between them is correctly a no-op, which is why the
    distinct evidence below spans 0.7 and 0.8.
    """
    from solsmith.kg.priors import PriorSet

    rows = [
        {"pattern_id": "gas.x", "runtime_delta": -400, "deploy_delta": 0,
         "solc_version": "0.7.6", "source_repo": "a"},
        {"pattern_id": "gas.x", "runtime_delta": -100, "deploy_delta": 0,
         "solc_version": "0.8.20", "source_repo": "b"},
    ]
    p = PriorSet.from_graph(_FakeStore(rows))["gas.x"]
    assert len(p.solc_versions) == len(p.runtime_deltas)
    assert p.score("0.7.6") != p.score("0.8.20"), \
        "version weighting had no effect across compiler lines"


def test_weighting_is_a_no_op_within_one_compiler_line():
    """Stated in the priors docstring, and worth pinning: 0.8.20 and 0.8.35 match alike."""
    from solsmith.kg.priors import PriorSet

    p = PriorSet.from_graph(_FakeStore(_rows()))["gas.x"]
    assert p.score("0.8.20") == p.score("0.8.35")


def test_an_empty_version_never_matches():
    """`optimise` used to record the `--solc` argument, usually absent.

    An observation stored with "" is permanently unmatchable, so the version weighting
    that justifies storing a version at all can never fire on it.
    """
    from solsmith.kg.priors import PriorSet

    rows = [dict(r, solc_version="") for r in _rows()]
    priors = PriorSet.from_graph(_FakeStore(rows))
    assert priors["gas.x"].score("0.8.20") == priors["gas.x"].score("0.9.0")
