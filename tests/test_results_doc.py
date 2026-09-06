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
