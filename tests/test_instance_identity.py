"""An `Instance` id is a deduplication key, so it must be a content address.

`GraphStore.add_instance` does `MERGE (i:Instance {id:$id})`. The id was built from
Python's `hash()`, which is seeded per process (PEP 456), so the same before/after pair
produced a different id on every run -- and a different one per worker inside a single
`--jobs N` run.

Nothing merged. Each re-run appended another copy of the same observation, and
`empirical_saving_score` both counts those rows and damps by `log1p(len(rows))`. The
Empirical Saving Score therefore grew with how many times the experiment had been run,
which is the exact quantity BUILD_ORDER step 7 still has to show converges.

The stability test runs in a **subprocess** on purpose: inside one interpreter even the
old implementation looked stable, which is why nothing caught this.
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from solsmith.measure.gas import instance_id

BEFORE = "contract A { uint x; function f() public { x = x + 1; } }"
AFTER = "contract A { uint x; function f() public { unchecked { x = x + 1; } } }"


def test_the_same_observation_is_the_same_id_in_a_different_process():
    """A fresh interpreter means a fresh hash seed, which is what broke this."""
    expected = instance_id("gas.unchecked_increment", BEFORE, AFTER)
    script = (
        f"import sys; sys.path.insert(0, {str(ROOT)!r})\n"
        f"from solsmith.measure.gas import instance_id\n"
        f"print(instance_id('gas.unchecked_increment', {BEFORE!r}, {AFTER!r}))"
    )
    proc = subprocess.run([sys.executable, "-c", script],
                          capture_output=True, text=True, check=True, cwd=ROOT)
    assert proc.stdout.strip() == expected


def test_a_different_rewrite_is_a_different_id():
    a = instance_id("gas.unchecked_increment", BEFORE, AFTER)
    b = instance_id("gas.unchecked_increment", BEFORE, AFTER + " // tweak")
    assert a != b


def test_the_same_rewrite_under_a_different_pattern_is_a_different_id():
    """One round can apply several patterns; each owes its own evidence node."""
    assert (instance_id("gas.unchecked_increment", BEFORE, AFTER)
            != instance_id("vuln.explicit_overflow_check", BEFORE, AFTER))


def test_the_boundary_between_before_and_after_is_unambiguous():
    """Concatenating without a separator makes ("ab", "c") and ("a", "bc") collide."""
    assert instance_id("p", "ab", "c") != instance_id("p", "a", "bc")


def test_the_id_carries_its_pattern_for_readability():
    """Someone reading the graph should see what a node is evidence for."""
    assert instance_id("gas.foo", BEFORE, AFTER).startswith("gas.foo:")
