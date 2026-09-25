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

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from run_corpus import QUOTA_MARKER, resumable


def _row(path: str, **kw) -> dict:
    """A row with every field `ContractRow` declares, as a real artefact carries.

    The fixture used to write `{"path": ..., "error": ...}`, which `resumable` happily
    kept and `summarise` then crashed on with `KeyError: 'stage'` from inside a Counter
    comprehension -- naming neither the artefact nor the row. `resumable` now rejects a
    short row at the boundary; this keeps the fixture honest so the other tests exercise
    the real shape.
    """
    import sys as _sys
    from dataclasses import fields

    _sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from run_corpus import ContractRow

    row = {f.name: getattr(ContractRow(path=path), f.name) for f in fields(ContractRow)}
    row.update(kw)
    return row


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
        out = _artefact(tmp, [_row("a.sol")])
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
            _row("a.sol"),
            _row("b.sol", error=f"RuntimeError: {QUOTA_MARKER} for model x"),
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
        out = _artefact(tmp, [_row("a.sol", error="slither could not parse this")])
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
        out = _artefact(tmp, [_row("a.sol")], digest="0f0f0f0f")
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
        out = _artefact(Path(d), [_row("a.sol")], digest="not-this-tree")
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


def test_the_override_records_that_the_artefact_spans_two_pipelines(toolchain):
    """An arm needing more than one day of quota cannot avoid a digest change forever.

    Any edit to the package or the runner -- down to the order of two print statements,
    which is what happened here -- changes `pipeline_digest`. With refusal as the only
    option, the LLM arm could never be finished: it aborts at ~135 of 143 every day, and
    every day the tree has moved. That is a mechanism defeating the measurement it exists
    to protect.

    So the override exists, and it is not a way to silence the check. The merged artefact
    records both digests and `spans_pipeline_states`, which turns a judgement nobody can
    make reliably -- "was that edit material?" -- into a fact the reader can check.
    """
    import json
    import subprocess
    import tempfile

    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as d:
        corpus = Path(d) / "corpus"
        corpus.mkdir()
        for name in ("a.sol", "b.sol"):
            (corpus / name).write_text("pragma solidity ^0.4.24;\ncontract C {}\n")
        out = _artefact(Path(d), [_row(str(corpus / "a.sol"))],
                        digest="a-different-pipeline")
        proc = subprocess.run(
            [sys.executable, str(root / "scripts" / "run_corpus.py"),
             "--corpus", str(corpus), "--resume", "--resume-across-pipelines",
             "--jobs", "1", "--out", str(out)],
            capture_output=True, text=True, cwd=root, check=False)
        assert proc.returncode == 0, (proc.stdout[-400:], proc.stderr[-400:])
        merged = json.loads(out.read_text())

    assert "resuming ACROSS pipeline states" in proc.stderr
    run = merged["run"]
    assert run["spans_pipeline_states"] is True
    assert run["resumed_from"]["pipeline_digest"] == "a-different-pipeline"
    assert run["pipeline_digest"] != "a-different-pipeline"
    # The kept row survived and the missing one was measured.
    assert {Path(r["path"]).name for r in merged["rows"]} == {"a.sol", "b.sol"}


def test_a_short_row_is_refused_at_the_boundary_not_inside_summarise():
    """A resumed run reads a file written hours or days earlier, possibly edited by hand.

    A row missing a field used to survive `resumable` and surface as `KeyError: 'stage'`
    from inside a Counter comprehension in `summarise`, naming neither the artefact nor
    the row. Found by a test fixture that wrote a two-key row, which is exactly the shape
    a truncated or hand-edited artefact has.
    """
    import tempfile


    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        out = _artefact(tmp, [{"path": "a.sol", "error": ""}])
        with pytest.raises(SystemExit) as exc:
            resumable(out, [Path("a.sol"), Path("b.sol")])
    msg = str(exc.value)
    assert "cannot be resumed" in msg
    assert "a.sol" in msg and "stage" in msg, msg


def test_spanning_two_pipelines_is_sticky_across_a_later_resume():
    """Once an artefact holds rows from two pipeline states, it always does.

    The flag is computed fresh on every resume as "prior digest != this tree". That is
    right the first time and wrong afterwards: a second resume sees a prior the first
    resume already rewrote, finds the digests equal, and sets the flag to False --
    erasing the record that 130 of the rows came from somewhere else.

    Observed on the real LLM arm. It was resumed across a digest change on 2026-09-15,
    then again within one state on the 16th, and the completed artefact claimed all 142
    rows came from one version of the code. The rows are fine; the provenance was not,
    and provenance that quietly becomes false is worse than none, because the note it
    feeds looks like a check that ran.

    Fixed by OR-ing with the prior's flag rather than recomputing it, and by appending to
    a digest chain instead of overwriting a single `resumed_from`. `results_table.assembled`
    reads the chain, so a two-hop resume prints the states it actually spanned instead of
    "x -> x".
    """
    import json
    import subprocess
    import tempfile

    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as d:
        corpus = Path(d) / "corpus"
        corpus.mkdir()
        for name in ("a.sol", "b.sol"):
            (corpus / name).write_text("pragma solidity ^0.4.24;\ncontract C {}\n")
        out = _artefact(Path(d), [_row(str(corpus / "a.sol"))])
        # A prior that already records a span, with a digest matching this tree.
        payload = json.loads(out.read_text())
        from solsmith.eval.provenance import pipeline_digest

        payload["run"]["pipeline_digest"] = pipeline_digest()
        payload["run"]["spans_pipeline_states"] = True
        out.write_text(json.dumps(payload))

        subprocess.run(
            [sys.executable, str(root / "scripts" / "run_corpus.py"),
             "--corpus", str(corpus), "--resume", "--jobs", "1", "--out", str(out)],
            capture_output=True, text=True, cwd=root, check=False)
        merged = json.loads(out.read_text())

    assert merged["run"]["spans_pipeline_states"] is True, (
        "a later resume erased the record that earlier rows came from another pipeline")


def test_an_interrupted_run_leaves_a_resumable_checkpoint(toolchain):
    """The defect that cost 123 contracts of LLM quota on 2026-09-18.

    The artefact was written exactly once, at the end, so a run killed twenty contracts
    from the finish left nothing at all -- and `--resume` cannot resume from a file that
    does not exist. Every completed contract now rewrites it.

    Killed with SIGKILL rather than SIGTERM on purpose: the point is to survive the case
    where no cleanup handler runs, which is what a session ending under the process looks
    like.
    """
    import json
    import os
    import signal
    import subprocess
    import tempfile
    import time

    root = Path(__file__).resolve().parents[1]
    corpus = root / "corpus" / "smartbugs" / "reentrancy"
    if not corpus.exists():                                      # pragma: no cover
        pytest.skip("SmartBugs corpus not present")
    # It measures real contracts, so it needs the real toolchain. It used to pass without
    # one -- every contract failed at once on `FileNotFoundError: 'forge'`, which wrote a
    # checkpoint full of error rows -- and so proved nothing on exactly the machines that
    # could not run it.
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "arm.json"
        proc = subprocess.Popen(
            [sys.executable, "-u", str(root / "scripts" / "run_corpus.py"),
             "--corpus", str(corpus), "--limit", "4", "--jobs", "2",
             "--patcher", "deterministic", "--out", str(out)],
            cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 300
        # Stops as soon as the runner exits, rather than waiting out the deadline for a
        # file a dead process will never write -- which is how a refusal at startup
        # turned into a five-minute test.
        while time.time() < deadline and not out.exists() and proc.poll() is None:
            time.sleep(2)
        wrote_early = out.exists()
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=60)

        assert wrote_early, "nothing was written before the run was killed"
        payload = json.loads(out.read_text())

    assert payload["rows"], "the checkpoint holds no rows"
    assert payload["run"]["in_progress"] is True, (
        "a checkpoint must say so, or it reads as a finished run over fewer contracts")


def test_a_checkpoint_is_refused_for_publication():
    """`in_progress` has to reach the reporting side, or the guard is decoration."""
    import sys as _sys
    from pathlib import Path as _P

    _sys.path.insert(0, str(_P(__file__).resolve().parents[1] / "scripts"))
    import results_table as rt

    done = {"run": {"in_progress": False}, "summary": {},
            "rows": [{"path": f"{i}.sol"} for i in range(10)]}
    mid = {"run": {"in_progress": True}, "summary": {},
           "rows": [{"path": f"{i}.sol"} for i in range(4)]}
    assert rt.aborted({"deterministic": done, "llm": done}) == []
    flagged = rt.aborted({"deterministic": done, "llm": mid})
    assert [n for n, _, _ in flagged] == ["llm"]
    assert flagged[0][2] == 6


def test_settings_drift_is_named_and_the_operational_ones_ignored():
    """The digest covers code. An LLM arm resumed after the model in .env changed would
    otherwise splice two models into one artefact."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from run_corpus import config_drift

    base = {"llm": {"model": "m1", "temperature": 0.0, "max_retries": 5},
            "loop": {"failure_key": "first_active"}, "verify": {"fuzz_seed": "0x2a"},
            "neo4j": {"uri": "bolt://a"}}
    same_run = {**base, "llm": {**base["llm"], "max_retries": 9},
                "neo4j": {"uri": "bolt://b"}}
    assert config_drift(base, same_run) == {}, "retries and the graph address decide nothing"
    moved = {**base, "llm": {**base["llm"], "model": "m2"}, "verify": {"fuzz_seed": "0x4"}}
    assert config_drift(base, moved) == {"llm.model": ("m1", "m2"),
                                         "verify.fuzz_seed": ("0x2a", "0x4")}
    assert config_drift(None, moved) == {}, "an artefact that predates settings is not flagged"


def test_main_refuses_to_resume_across_changed_settings():
    import subprocess
    import tempfile

    from solsmith.eval.provenance import effective_config, pipeline_digest

    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as d:
        corpus = Path(d) / "corpus"
        corpus.mkdir()
        (corpus / "b.sol").write_text("pragma solidity ^0.4.24;\ncontract B {}\n")
        cfg = effective_config()
        cfg["llm"] = {**cfg["llm"], "model": "a-model-this-tree-is-not-using"}
        out = _artefact(Path(d), [_row("a.sol")], digest=pipeline_digest())
        payload = json.loads(out.read_text())
        payload["run"]["config"] = cfg
        out.write_text(json.dumps(payload))
        proc = subprocess.run(
            [sys.executable, str(root / "scripts" / "run_corpus.py"),
             "--corpus", str(corpus), "--resume", "--out", str(out)],
            capture_output=True, text=True, cwd=root, check=False)
    assert proc.returncode == 2, (proc.stdout[-300:], proc.stderr[-300:])
    assert "different settings" in proc.stderr and "llm.model" in proc.stderr
