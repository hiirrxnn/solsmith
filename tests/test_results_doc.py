"""The results chapter must agree with the artefacts it says it was generated from.

`docs/RESULTS.md` opened with "every number here is produced by `scripts/results_table.py`
from the committed artefacts, so it can be regenerated rather than transcribed" -- and it
had drifted anyway. The tables were generated once; the artefacts were then regenerated
by a later corpus run; nobody re-ran the script. `unchecked_low_level_calls` sat at 10
verified against an artefact saying 13, two classes were missing from the table, and the
headline read "44 repairs" directly beneath a funnel line reading 48.

Every one of those was invisible to the test suite, because no test compared the prose to
the data. This one does. It is the cheapest possible guard on the numbers that go into a
thesis, and the one place where "the docs are stale" is a build failure rather than an
apology.
"""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "results_table.py"
DOC = ROOT / "docs" / "RESULTS.md"
ARTEFACTS = [ROOT / "rq1-smartbugs-deterministic.json", ROOT / "rq1-smartbugs-llm.json"]


@pytest.mark.skipif(not any(a.exists() for a in ARTEFACTS),
                    reason="corpus artefacts not present in this checkout")
def test_results_chapter_matches_the_committed_artefacts():
    proc = subprocess.run([sys.executable, str(SCRIPT), "--check"],
                          cwd=ROOT, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, (
        "a document disagrees with the corpus artefacts. "
        "Run `python scripts/results_table.py --write`.\n\n" + proc.stdout
    )


@pytest.mark.parametrize("doc", ["docs/RESULTS.md", "docs/EXPERIMENTS.md", "README.md"])
def test_every_generated_block_is_closed(doc):
    """An unclosed marker makes `--write` a no-op and `--check` pass on a stale doc."""
    text = (ROOT / doc).read_text()
    opened = [ln.split(":")[1].split("-->")[0].strip()
              for ln in text.splitlines() if ln.startswith("<!-- BEGIN GENERATED")]
    closed = [ln.split(":")[1].split("-->")[0].strip()
              for ln in text.splitlines() if ln.startswith("<!-- END GENERATED")]
    assert opened, f"{doc} has no generated blocks at all"
    assert opened == closed, f"markers do not pair: opened={opened} closed={closed}"


def test_the_generator_covers_every_doc_that_carries_markers():
    """A doc with markers that `results_table.py` does not know about is never written.

    It would pass `--check` forever while going stale, which is the failure mode the
    whole mechanism exists to remove -- one file quietly exempt from it is worse than
    none, because the marker reads as a guarantee.
    """
    sys.path.insert(0, str(ROOT / "scripts"))
    from results_table import DOCS

    registered = {p.as_posix() for p in DOCS}
    with_markers = {p.relative_to(ROOT).as_posix()
                    for p in [*ROOT.glob("*.md"), *(ROOT / "docs").glob("*.md")]
                    if "<!-- BEGIN GENERATED" in p.read_text()}
    assert with_markers <= registered, (
        f"unregistered docs carry generated blocks: {sorted(with_markers - registered)}")


def test_the_generator_refuses_to_write_a_block_the_doc_lacks():
    """A missing marker must fail loudly, not be skipped."""
    sys.path.insert(0, str(ROOT / "scripts"))
    from results_table import splice

    with pytest.raises(SystemExit, match="no 'nonexistent' block"):
        splice("# a doc with no markers\n", "nonexistent", "body")


def test_a_run_that_aborted_on_quota_is_not_published():
    """`run_corpus.py` stops when the LLM daily quota runs out, rather than grinding
    through the remaining contracts to produce a file of identical errors that reads as a
    failed method. It says so on the console -- "these results are NOT a measurement" --
    and records `summary.aborted_quota` in the artefact.

    Nothing read it. One run lost the last 15 of 143 contracts and this generator rewrote
    every table from it without a word: a corpus-wide verified count, a per-class
    breakdown and a cost-per-repair figure, all describing 128 contracts and labelled as
    the corpus. It was caught because the wall-clock column looked wrong, which is not a
    control.
    """
    import sys
    from pathlib import Path as _P

    sys.path.insert(0, str(_P(__file__).resolve().parents[1] / "scripts"))
    import results_table as rt

    full = {"summary": {}, "rows": [{"path": f"{i}.sol"} for i in range(143)]}
    short = {"summary": {"aborted_quota": True},
             "rows": [{"path": f"{i}.sol"} for i in range(128)]}

    assert rt.aborted({"deterministic": full, "llm": full}) == []
    flagged = rt.aborted({"deterministic": full, "llm": short})
    assert [name for name, _, _ in flagged] == ["llm"]
    assert flagged[0][2] == 15, "the shortfall must be counted against the complete arm"


def test_an_arm_that_finished_is_never_flagged():
    """The control. `aborted_quota` absent or false is an ordinary complete run, and a
    guard that fired on those would simply be turned off."""
    import sys
    from pathlib import Path as _P

    sys.path.insert(0, str(_P(__file__).resolve().parents[1] / "scripts"))
    import results_table as rt

    rows = [{"path": f"{i}.sol"} for i in range(143)]
    assert rt.aborted({"llm": {"summary": {"aborted_quota": False}, "rows": rows}}) == []
    assert rt.aborted({"llm": {"summary": {}, "rows": rows}}) == []
