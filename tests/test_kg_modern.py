"""The modern-code graph's selection rules (`scripts/disl_extract.py`, `scripts/kg_modern.py`).

The build itself needs a second Neo4j and an hour, so it is not run here. What is tested
is what decides which real contracts enter it, since a silent change to those rules would
change every number the comparison reports.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


dx = _load("disl_extract")
km = _load("kg_modern")

SELF_CONTAINED = "pragma solidity ^0.8.19;\ncontract A { function f() external {} }\n"


@pytest.mark.parametrize("row, why", [
    ({"language": "Solidity", "compiler_version": "v0.8.19+commit.7dd6d404",
      "source_code": SELF_CONTAINED}, None),
    ({"language": "Vyper", "compiler_version": "v0.3.7", "source_code": "@external"},
     "not Solidity"),
    ({"language": "Solidity", "compiler_version": "v0.7.6+commit.7338295f",
      "source_code": SELF_CONTAINED}, "not compiled with 0.8"),
    # A decomposed file that imports a sibling cannot be compiled alone.
    ({"language": "Solidity", "compiler_version": "v0.8.19",
      "source_code": 'import "./IERC20.sol";\n' + SELF_CONTAINED}, "imports another file"),
    ({"language": "Solidity", "compiler_version": "v0.8.19", "source_code": "   "}, "empty"),
])
def test_only_self_contained_0_8_solidity_is_kept(row, why):
    assert dx.keep(row) == why


def test_an_import_inside_a_comment_or_string_is_not_an_import():
    """Only a line that begins with `import` is one."""
    src = '// see import "./X.sol" below\n' + SELF_CONTAINED
    assert dx.keep({"language": "Solidity", "compiler_version": "v0.8.1",
                    "source_code": src}) is None


@pytest.mark.parametrize("version, line", [
    ("0.8.36", "0.8"), ("0.4.26", "0.4"), ("v0.5.17+commit.d19bba13", "0.5"),
    ("", "unknown"), (None, "unknown"),
])
def test_compiler_lines_are_read_from_any_spelling(version, line):
    assert km._minor(version) == line


def test_the_second_server_never_takes_the_thesis_graphs_ports():
    assert km.BOLT != 7687 and km.HTTP != 7474
    assert km.URI.endswith(f":{km.BOLT}")
