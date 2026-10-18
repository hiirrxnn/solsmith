"""Internal invariants of the corpus artefacts, and of everything derived from them.

Both documents reported the verified-set overlap as "37 in common, 7 only the rule
library" while the same page's table said the rule library verified 48. 37 + 7 is 44.
Nobody had to look anything up to catch that -- the numbers contradicted each other on
one screen -- and nothing did, because no test ever asked whether the figures add up.

These are the arithmetic checks that would have. They are deliberately about *internal*
consistency: not "is 48 the right answer" (only a re-run can say) but "do the numbers
this repository publishes agree with each other".
"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

ARTEFACTS = {
    "deterministic": ROOT / "rq1-smartbugs-deterministic.json",
    "llm": ROOT / "rq1-smartbugs-llm.json",
}
PRESENT = {k: v for k, v in ARTEFACTS.items() if v.exists()}
pytestmark = pytest.mark.skipif(not PRESENT, reason="no corpus artefacts in this checkout")


def _load(name):
    return json.loads(ARTEFACTS[name].read_text())


@pytest.mark.parametrize("name", sorted(PRESENT))
def test_the_funnel_never_widens(name):
    """Reaching a later stage implies passing every earlier one."""
    f = _load(name)["summary"]["funnel"]
    counts = [f[s] for s in ("discovered", "parsed", "compiled", "planned",
                             "patched", "verified")]
    assert counts == sorted(counts, reverse=True), f


@pytest.mark.parametrize("name", sorted(PRESENT))
def test_every_round_is_either_accepted_or_has_a_rejection_reason(name):
    """A round that is neither would be invisible in every rejection table."""
    for r in _load(name)["rows"]:
        assert r["rounds"] == r["accepted"] + len(r["reject_reasons"]), r["path"]


@pytest.mark.parametrize("name", sorted(PRESENT))
def test_the_verified_stage_counts_contracts_with_an_accepted_round(name):
    d = _load(name)
    assert d["summary"]["funnel"]["verified"] == sum(1 for r in d["rows"] if r["accepted"])


@pytest.mark.parametrize("name", sorted(PRESENT))
def test_exploits_closed_never_exceeds_accepted_rounds(name):
    """Each closed exploit belongs to an accepted round; more would be double-counting."""
    d = _load(name)
    assert d["summary"]["exploits_closed"] <= sum(r["accepted"] for r in d["rows"])


@pytest.mark.skipif(len(PRESENT) < 2, reason="needs both arms")
def test_the_verified_set_partition_adds_up():
    """The check that was missing: 37 shared + 7 only-rules = 44, and the arm verified 48."""
    from results_table import verified_sets

    arms = {k: _load(k) for k in PRESENT}
    v = verified_sets(arms)
    det = sum(1 for r in arms["deterministic"]["rows"] if r["accepted"])
    llm = sum(1 for r in arms["llm"]["rows"] if r["accepted"])
    assert v["common"] + v["only_rules"] == det
    assert v["common"] + v["only_model"] == llm


@pytest.mark.skipif("deterministic" not in PRESENT, reason="needs the deterministic arm")
def test_the_per_class_table_covers_every_contract():
    """A class silently dropped from the table is how two of them went missing once."""
    from results_table import per_class

    d = _load("deterministic")
    by_class = per_class(d)
    assert sum(n for n, _p, _v in by_class.values()) == len(d["rows"])
    assert sum(v for _n, _p, v in by_class.values()) == d["summary"]["funnel"]["verified"]


@pytest.mark.skipif("deterministic" not in PRESENT, reason="needs the deterministic arm")
def test_a_verified_contract_is_a_repair_or_an_optimisation_and_never_both_counts():
    """Gas-only rounds can be accepted, so `verified` stopped meaning `repaired`."""
    from results_table import per_class, per_class_repairs

    d = _load("deterministic")
    split, whole = per_class_repairs(d), per_class(d)
    for cls, (n, planned, rep, opt) in split.items():
        assert (n, planned, rep + opt) == whole[cls]
    assert sum(v[2] for v in split.values()) == sum(
        1 for r in d["rows"] if r["accepted"] and r.get("exploits_closed", 0))


# ------------------------------------------------------------------ error attribution

def test_a_slither_failure_is_attributed_to_slither_not_to_a_later_stage():
    """`SlitherUnavailable` is raised by our own wrapper, so its traceback never contains
    `/slither/` and the origin test cannot see it.

    Without an explicit case it fell through to `compiled`, which moved the two
    SmartBugs files Slither has never been able to parse out of `discovered` -- a
    third-party parser limit recorded against a stage this project owns. The funnel's
    whole purpose is not attributing other people's losses to the patcher.
    """
    import inspect
    import sys as _sys

    _sys.path.insert(0, str(ROOT / "scripts"))
    import run_corpus

    src = inspect.getsource(run_corpus.run_one)
    assert "SlitherUnavailable" in src, (
        "run_one no longer recognises the wrapper's exception; a Slither parse failure "
        "will be filed as a later-stage loss")
    # It must be tested *before* the message-based branches, which would claim it first.
    assert src.index("SlitherUnavailable") < src.index('"does not compile" in low')


# ------------------------------------------------------- arms measured on one revision

def test_a_mismatched_pair_is_flagged():
    """Two arms from different revisions must not be compared silently.

    Re-running one arm and not the other is the ordinary way to break a comparison, and
    it happened: three targeting fixes took the deterministic arm from 48 verified to 60
    while the LLM arm still held pre-fix numbers, because reproducing it costs API quota.
    Read together, the rule library appeared to have gained 13 contracts on the model
    that it had not gained.
    """
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from results_table import provenance_warning

    same = {"deterministic": {"run": {"git_commit": "abc1234", "pipeline_digest": "dd"}},
            "llm": {"run": {"git_commit": "zzz9999", "pipeline_digest": "dd"}}}
    assert provenance_warning(same) == "", (
        "same pipeline, different commits: a docs-only commit must not fire the banner")

    differing = {"deterministic": {"run": {"git_commit": "abc1234", "pipeline_digest": "dd"}},
                 "llm": {"run": {"git_commit": "def5678", "pipeline_digest": "ee"}}}
    assert "different revisions" in provenance_warning(differing)


def test_an_artefact_with_no_provenance_counts_as_unknown():
    """Silence is not agreement. An artefact written before provenance existed records
    no commit, and treating that as "same as the others" is how the mismatch above
    survived a regeneration."""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from results_table import provenance_warning

    mixed = {"deterministic": {"run": {"git_commit": "abc1234", "pipeline_digest": "dd"}},
             "llm": {"summary": {}}}
    warning = provenance_warning(mixed)
    assert "unknown" in warning


def test_a_single_arm_is_never_flagged():
    """One arm cannot disagree with itself, and a banner over a single-arm table would
    be noise that trains readers to ignore it."""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from results_table import provenance_warning

    assert provenance_warning(
        {"deterministic": {"run": {"git_commit": "abc1234", "pipeline_digest": "dd"}}}) == ""
    assert provenance_warning({"deterministic": None, "llm": None}) == ""


# ------------------------------------------------------------- artefacts vs the tree

def test_staleness_is_reported_against_the_current_pipeline():
    """The cross-arm banner cannot see every arm being equally out of date.

    It compares arms to each other, so two artefacts from the same stale revision agree
    and pass. And it says nothing at all about an artefact no table pairs:
    `attackers.json` sat at a 2026-09-07 revision through three rounds of targeting
    fixes, feeding a reach table that read as current.
    """
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from glob import glob

    from results_table import ARTEFACTS, registered, stale_artefacts

    from solsmith.eval.provenance import pipeline_digest

    stale = {name for name, _, _ in stale_artefacts()}
    assert all(registered(n) for n in stale), "reported an artefact that is not registered"

    # Whatever is *not* stale must genuinely carry this tree's digest.
    import json

    present = {n for pattern, _ in ARTEFACTS for n in glob(pattern)}
    for name in present - stale:
        payload = json.loads(Path(name).read_text())
        run = (payload.get("run") if isinstance(payload, dict) else None) or {}
        assert run.get("pipeline_digest") == pipeline_digest(), name


def test_every_registered_artefact_names_how_to_rebuild_it():
    """A staleness report that does not say what to run is a complaint."""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from results_table import ARTEFACTS

    for name, how in ARTEFACTS:
        assert how.startswith("scripts/"), f"{name}: {how!r} is not a runnable command"
        script = Path(__file__).resolve().parents[1] / how.split()[0]
        assert script.exists(), f"{name} points at {script}, which is not in the repository"


def test_the_arms_the_tables_read_are_registered():
    """`ARMS` and `ARTEFACTS` drifting apart is how an artefact escapes the check."""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from results_table import ARMS, registered

    for path in ARMS.values():
        assert registered(str(path)), f"{path} feeds a table but is not registered"
