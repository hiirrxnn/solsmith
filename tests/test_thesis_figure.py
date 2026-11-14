"""The thesis's pattern-layer figure is drawn from the graph; what it draws is checked here.

The midterm's version was drawn once and showed 16 rewrites under a text that said 19, so
the figure is now generated (`scripts/thesis_figure.py`). These tests need neither Neo4j
nor Graphviz: they check the DOT source the script hands to `dot`.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from thesis_figure import dot_source, pipeline_source

COLUMNS = {
    "Preconditions": ["has_external_call"],
    "Preconditions (cont.)": ["write_after_external_call"],
    "Gas rewrites": ["gas.storage_to_memory_cache"],
    "Security rewrites": ["vuln.cei_reorder"],
    "Security properties": ["reentrancy_safe"],
}
EDGES = [
    ("vuln.cei_reorder", "REQUIRES", "write_after_external_call"),
    ("vuln.cei_reorder", "ESTABLISHES", "reentrancy_safe"),
    ("gas.storage_to_memory_cache", "MAY_VIOLATE", "reentrancy_safe"),
    # Neo4j stores the conflict in both directions.
    ("gas.storage_to_memory_cache", "CONFLICTS_WITH", "vuln.cei_reorder"),
    ("vuln.cei_reorder", "CONFLICTS_WITH", "gas.storage_to_memory_cache"),
]


def test_every_node_is_drawn_under_its_short_name():
    dot = dot_source(COLUMNS, EDGES)
    for members in COLUMNS.values():
        for m in members:
            assert f'"{m}" [label="{m.split(".", 1)[-1]}"' in dot


def test_a_conflict_stored_both_ways_is_drawn_once_with_two_heads():
    dot = dot_source(COLUMNS, EDGES)
    conflict = [line for line in dot.splitlines() if "dir=both" in line]
    assert len(conflict) == 1


def test_every_other_edge_is_drawn():
    dot = dot_source(COLUMNS, EDGES)
    assert '"vuln.cei_reorder" -> "write_after_external_call"' in dot
    assert '"vuln.cei_reorder" -> "reentrancy_safe"' in dot
    assert "style=dashed" in dot                       # MAY_VIOLATE reads as a risk


def test_the_pipeline_figure_states_the_graph_it_was_drawn_from():
    counts = {"Pattern": 19, "Precondition": 24, "SecurityProperty": 9, "Contract": 21562,
              "Function": 97013, "StateVar": 81506, "Modifier": 11812, "Instance": 43}
    dot = pipeline_source(counts)
    assert "19 rewrites, 24 preconditions, 9 security" in dot
    # The code layer is the four code labels, not the evidence the runs add.
    assert "211,893 nodes from 21,562 real contracts" in dot
