"""RQ4a and RQ3 judge the same rounds, so they must count the same refutations."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import results_table
import rq4a_table


def test_rq4a_counts_every_refutation_rq3_counts():
    # The lock-out was added to RQ3 when the probe arrived and never to RQ4a, whose
    # refuted column then undercounted every arm.
    assert set(rq4a_table.REFUTED) == set(results_table.REFUTED)
    assert set(rq4a_table.UNDECIDED) == set(results_table.UNDECIDED)
