"""Counters that recognise an event by the prefix of a message someone else wrote.

Three places in the pipeline record a fact as prose and a second place counts it by
matching the start of that prose:

    planner.py      "CONFLICT IGNORED: ..."        -> optimise.RoundOutcome.conflict_ignored
    retriever.py    "contextually blacklisted: ..." -> optimise.RoundOutcome.blacklisted
    optimise.py     "equivalence not established"   -> optimise's undecided-round count

Reword either end and the counter silently reads zero. Nothing raises, no test of either
module fails, and the artefact reports the mechanism as inert -- which is precisely the
ambiguity that made the `no_feedback` ablation unreadable twice, and the defect class this
repository keeps finding: a number that is absent for a reason nobody can see.

The better fix is a named constant imported by both ends rather than a literal at each,
and that is the change to make when one of these next needs editing. This file is the
cheap half: it does not remove the coupling, it refuses to let it break quietly.
"""
from __future__ import annotations

import inspect

import pytest

from solsmith import optimise as opt
from solsmith.retrieval import planner, retriever

# (marker, module that writes it, module that counts it)
MARKERS = [
    ("CONFLICT IGNORED", planner, opt),
    ("contextually blacklisted", retriever, opt),
    ("equivalence not established", opt, opt),
]


@pytest.mark.parametrize(("marker", "writer", "reader"),
                         MARKERS, ids=[m[0] for m in MARKERS])
def test_both_ends_of_the_marker_still_agree(marker, writer, reader):
    assert marker in inspect.getsource(writer), (
        f"{writer.__name__} no longer writes {marker!r}; the counter in "
        f"{reader.__name__} now reads zero and nothing says so")
    assert marker in inspect.getsource(reader), (
        f"{reader.__name__} no longer recognises {marker!r}")


def test_the_markers_stay_distinguishable():
    """No marker may be a prefix of another, or one counter would absorb the other's
    events -- the same way a precondition exclusion must not be counted as a blacklist."""
    names = [m for m, _, _ in MARKERS]
    for a in names:
        for b in names:
            if a is not b:
                assert not b.startswith(a), f"{b!r} would also match {a!r}"
