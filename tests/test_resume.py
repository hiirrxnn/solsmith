"""Finishing a corpus arm across two days without averaging two pipelines.

One day's free-tier quota buys roughly 128 of the 143 SmartBugs contracts under the LLM
patcher. `run_corpus.py` correctly aborts when the key is spent rather than producing a
file of identical errors -- but `--out` was rewritten from scratch on every invocation, so
there was no way to finish the remaining fifteen the next day. The arm was structurally
unmeasurable, and sat stale in the staleness report for exactly that reason.

`--resume` closes that, and the two rules below are what stop it from closing it
dishonestly. Both are the same defect class this repository keeps finding: an artefact
that looks like one complete measurement and is not.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from run_corpus import QUOTA_MARKER, resumable


def _artefact(tmp: Path, rows: list[dict], digest: str = "abc123") -> Path:
    out = tmp / "arm.json"
    out.write_text(json.dumps({
        "run": {"pipeline_digest": digest, "git_commit": "deadbee",
                "finished_utc": "2026-09-14T12:00:00+00:00"},
        "summary": {}, "rows": rows,
    }))
    return out


def test_a_missing_artefact_means_everything_is_still_to_do():
    files = [Path("a.sol"), Path("b.sol")]
    keep, todo, prior = resumable(Path("/nonexistent/arm.json"), files)
    assert keep == [] and todo == files and prior is None


def test_contracts_already_measured_are_not_measured_again():
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        out = _artefact(tmp, [{"path": "a.sol", "error": ""}])
        keep, todo, prior = resumable(out, [Path("a.sol"), Path("b.sol")])
    assert [r["path"] for r in keep] == ["a.sol"]
    assert todo == [Path("b.sol")]
    assert prior["pipeline_digest"] == "abc123"


def test_a_quota_casualty_is_re_run_not_kept():
    """The rule that matters most.

    A row that failed because the key was spent says nothing about the contract. Keeping
    it would record "measured, and it failed" for a contract the pipeline never got to --
    and it would do so permanently, because every later resume would see the row and skip
    it. The arm would look complete and be wrong in fifteen places.
    """
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        out = _artefact(tmp, [
            {"path": "a.sol", "error": ""},
            {"path": "b.sol", "error": f"RuntimeError: {QUOTA_MARKER} for model x"},
        ])
        keep, todo, _ = resumable(out, [Path("a.sol"), Path("b.sol")])
    assert [r["path"] for r in keep] == ["a.sol"]
    assert todo == [Path("b.sol")], "the quota casualty must be measured again"


def test_an_ordinary_error_is_a_result_and_is_kept():
    """The control. A contract Slither cannot parse has been measured; re-running it
    every day would spend quota re-deriving a fact the artefact already holds."""
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        out = _artefact(tmp, [{"path": "a.sol", "error": "slither could not parse this"}])
        keep, todo, _ = resumable(out, [Path("a.sol")])
    assert [r["path"] for r in keep] == ["a.sol"]
    assert todo == []


def test_the_digest_is_returned_so_the_caller_can_refuse():
    """`resumable` does not enforce the digest itself -- `main` does, because refusing is
    a process decision and this function is also useful for inspection. What it must do is
    hand back the field, or the check cannot happen at all.

    Merging rows from two pipeline states is precisely what `pipeline_digest` exists to
    prevent, and a resume is the easiest way to do it by accident: yesterday's rows and
    today's code, averaged into one column, saying so nowhere.
    """
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        out = _artefact(tmp, [{"path": "a.sol", "error": ""}], digest="0f0f0f0f")
        _, _, prior = resumable(out, [Path("a.sol"), Path("b.sol")])
    assert prior["pipeline_digest"] == "0f0f0f0f"
    assert prior["git_commit"] == "deadbee"


def test_main_refuses_to_resume_across_a_pipeline_change():
    """The refusal itself, exercised end to end through the CLI."""
    import subprocess
    import tempfile

    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as d:
        # A corpus of its own rather than the repo's: `corpus/` is gitignored, so a test
        # that points at it fails in any checkout that has not downloaded SmartBugs --
        # and fails for the wrong reason, because file discovery runs before the resume
        # check and exits first with "no .sol files".
        corpus = Path(d) / "corpus"
        corpus.mkdir()
        (corpus / "b.sol").write_text("pragma solidity ^0.4.24;\ncontract B {}\n")
        out = _artefact(Path(d), [{"path": "a.sol", "error": ""}], digest="not-this-tree")
        proc = subprocess.run(
            [sys.executable, str(root / "scripts" / "run_corpus.py"),
             "--corpus", str(corpus), "--resume", "--out", str(out)],
            capture_output=True, text=True, cwd=root, check=False)
    assert proc.returncode == 2, (proc.stdout[-400:], proc.stderr[-400:])
    assert "measured by different code" in proc.stderr


def test_the_abort_banner_reads_as_whole_sentences():
    """The resume hint was inserted into the middle of the existing warning.

    It printed "The remaining 8 contracts / Re-run with --resume tomorrow ... / would all
    fail the same way", splitting a sentence across three lines of unrelated advice. This
    is the one message in the runner that someone reads while deciding whether a result is
    usable, and it was garbled at exactly that moment -- by an edit whose only purpose was
    to make that moment easier to act on.

    Checked by reassembling the printed lines, because the defect is invisible in the
    source: each individual string is well-formed and only their order is wrong.
    """
    import ast
    import inspect
    import re
    import textwrap

    import run_corpus

    tree = ast.parse(textwrap.dedent(inspect.getsource(run_corpus.main)))
    # Every string the abort block prints, in source order. Taken from the AST rather
    # than by regex because the surrounding code is full of f-strings whose braces and
    # quotes defeat any pattern simple enough to trust.
    pieces: list[str] = []
    collecting = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "print":
            for arg in node.args:
                for sub in ast.walk(arg):
                    if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                        if "ABORTED:" in sub.value:
                            collecting = True
                        if collecting:
                            pieces.append(sub.value)
    text = re.sub(r"\s+", " ", " ".join(pieces))
    assert "contracts would all fail the same way" in text, text
    assert text.index("record of an experiment") < text.index("--resume"), (
        "the resume advice must follow the warning, not interrupt it")
