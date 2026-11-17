"""What a person hands the tool that is not a well-formed contract file.

Found by trying them on 2026-11-17, the day the project was called finished. None of these
is a bug in the pipeline's reasoning; all of them were the first thing a new user would
have seen. A missing path, a directory and a README each ended in a traceback; a file saved
with a byte-order mark was reported as a syntax error on a line that visibly began with
`pragma`; an abstract contract was reported as a failure of our own scaffolding.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.cli import app

COMMANDS = [["analyse"], ["frontier", "--fn", "f"], ["retrieve"], ["optimise"]]


@pytest.mark.parametrize("command", COMMANDS, ids=lambda c: c[0])
@pytest.mark.parametrize("kind, says", [
    ("missing", "no such file"),
    ("directory", "is a directory"),
    ("readme", "not a Solidity source file"),
])
def test_a_target_that_is_not_a_contract_file_is_refused_in_one_line(
        command, kind, says, tmp_path, capsys):
    target = {"missing": tmp_path / "nope.sol", "directory": tmp_path,
              "readme": tmp_path / "README.md"}[kind]
    if kind == "readme":
        target.write_text("# not a contract\n")
    with pytest.raises(SystemExit) as stop:
        app([command[0], str(target), *command[1:]])
    err = capsys.readouterr().err
    assert stop.value.code == 2
    assert says in err, err
    assert "Traceback" not in err


def test_a_real_contract_file_still_parses():
    """The check must not get in the way of the one input that is right."""
    from solsmith.cli import build_parser

    args = build_parser().parse_args(["optimise", "fixtures/Vault.sol"])
    assert args.target == Path("fixtures/Vault.sol")


def _needs_forge():
    if shutil.which("forge") is None:
        pytest.skip("forge not installed")


def test_a_byte_order_mark_is_not_a_syntax_error(tmp_path):
    """Editors on Windows write one. solc read it as the first token of the file."""
    _needs_forge()
    from solsmith.optimise import optimise

    path = tmp_path / "Input.sol"
    path.write_bytes(b"\xef\xbb\xbf" + b"pragma solidity ^0.8.20;\ncontract A {\n"
                     b"    uint256 x;\n    function f() public { x = 1; }\n}\n")
    report = optimise(path, patcher_kind="deterministic")
    assert report.original_source.startswith("pragma")


def test_an_abstract_contract_is_named_as_the_problem(tmp_path):
    """It has code, so "no contract with code" did not catch it, and it cannot be deployed,
    so the run died three stages later inside the generated gas probe."""
    _needs_forge()
    from solsmith.optimise import optimise

    path = tmp_path / "Input.sol"
    path.write_text("pragma solidity ^0.8.20;\n"
                    "abstract contract A { function f() public virtual; }\n")
    with pytest.raises(RuntimeError, match="A is abstract"):
        optimise(path, patcher_kind="deterministic")
