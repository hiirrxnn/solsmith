"""`validate_attackers.py` measures per-class actor reach, so its class map is the result.

The script's numbers are quoted per vulnerability class in docs/EXPERIMENTS.md RQ2b. Two
ways that table can be wrong without anything looking broken, and both have precedents in
this project:

* a class that maps to no actor gets one anyway. `.get(cls, "reentrancy-eth")` stood in
  this file, which is the same fall-through the *pipeline* was found to have -- every
  class silently got an actor that reenters and the results were filed under the class
  name that was asked for.
* a class maps to a detector string the actor table does not know, so `select_attacker`
  falls through to its own default and the harness documents itself as one class while
  running another's actor.

The second is the seam these tests cover: the script's map is the *producer* and
`harness_gen.ATTACKER_BY_DETECTOR` is the consumer, and nothing checked that they agree.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from validate_attackers import CLASS_TO_DETECTOR

from solsmith.verify.harness_gen import ATTACKER_BY_DETECTOR


def test_every_mapped_class_names_a_detector_the_actor_table_knows():
    """Otherwise the harness silently runs a different class's actor."""
    unknown = {cls: det for cls, det in CLASS_TO_DETECTOR.items()
               if det not in ATTACKER_BY_DETECTOR}
    assert not unknown, unknown


def test_distinct_classes_select_distinct_actors():
    """Two classes resolving to one actor would make their reach figures the same number.

    Reported side by side in RQ2B's table, that reads as two independent measurements.
    """
    actors = {cls: ATTACKER_BY_DETECTOR[det] for cls, det in CLASS_TO_DETECTOR.items()}
    assert len(set(actors.values())) == len(actors), actors


def test_the_map_has_no_default_and_covers_the_classes_it_claims():
    """The five classes RQ2b reports, and no silent sixth."""
    assert set(CLASS_TO_DETECTOR) == {
        "reentrancy", "access_control", "unchecked_low_level_calls",
        "bad_randomness", "time_manipulation"}


def test_a_class_with_no_actor_is_absent_rather_than_mapped_to_a_wrong_one():
    """`denial_of_service` and `front_running` have no actor; they must not be in here.

    docs/RESULTS.md reports them as 0% verified for a *declared* reason -- no repair
    pattern -- and a bogus reach number for them would contradict that with a measurement
    of something else entirely.
    """
    for absent in ("denial_of_service", "front_running", "short_addresses", "other"):
        assert absent not in CLASS_TO_DETECTOR


# ------------------------------------------------------------------ the reach table

def test_the_reach_table_reads_both_artefact_shapes():
    """The committed artefact is a bare list; the script now writes a wrapped dict.

    Re-running it costs an hour of Foundry, so the reader accepts both rather than
    stranding the artefact the current table is generated from.
    """
    import json

    import results_table

    rows = [{"class": "reentrancy", "verdict": "actor_fires"},
            {"class": "reentrancy", "verdict": "actor_blind"}]
    for payload in (rows, {"run": {"jobs": 4}, "rows": rows}):
        path = ROOT / "attackers.json"
        original = path.read_text() if path.exists() else None
        try:
            path.write_text(json.dumps(payload))
            table = results_table.reach_table()
            assert "1 exploits demonstrated, 2 of 2 contracts decided" in table
        finally:
            if original is not None:
                path.write_text(original)
            elif path.exists():
                path.unlink()


def test_reach_is_measured_over_decided_contracts_only():
    """A harness that would not compile says nothing about whether the actor can reach
    the bug, so folding it into the denominator reports a synthesis limit as an actor
    limit -- which is the distinction RQ2b is built on."""
    import json

    import results_table

    rows = ([{"class": "reentrancy", "verdict": "actor_fires"}]
            + [{"class": "reentrancy", "verdict": "actor_blind"}]
            + [{"class": "reentrancy", "verdict": "compile_error"}] * 8)
    path = ROOT / "attackers.json"
    original = path.read_text() if path.exists() else None
    try:
        path.write_text(json.dumps(rows))
        table = results_table.reach_table()
        assert "| 50% |" in table, table      # 1 of 2 decided, not 1 of 10
    finally:
        if original is not None:
            path.write_text(original)
        elif path.exists():
            path.unlink()
