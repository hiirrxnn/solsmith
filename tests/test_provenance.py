"""Artefacts must say what produced them, and readers must tolerate ones that do not.

Three artefact writers -- `validate_attackers.py`, `run_baseline.py` and the corpus
runners -- wrote bare lists of rows with nothing recording the corpus, the parallelism,
the patcher or the revision. That is how the RQ2b table drifted from `attackers.json`
with no way to tell, from the file, whether it was the run the prose described.

The tolerance half matters as much as the stamp. Artefacts written before the change are
committed and re-running them costs hours of Foundry, so stranding a real measurement to
tidy a format would be the wrong trade.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.eval.provenance import git_commit, rows_of, stamp


def test_a_stamp_names_the_script_the_time_and_the_revision():
    s = stamp("run_baseline.py", project="bench/staking")
    assert s["script"] == "run_baseline.py"
    assert s["finished_utc"].endswith("+00:00"), "timestamps must be unambiguous UTC"
    assert s["project"] == "bench/staking"
    assert "git_commit" in s


def test_the_revision_resolves_inside_a_checkout():
    """Not asserted equal to anything -- only that it is found, since it changes."""
    assert git_commit(), "git rev-parse failed inside the repository"


def test_a_stamp_never_raises_when_git_is_unavailable(monkeypatch):
    """An artefact must still be written on a machine without git."""
    import solsmith.eval.provenance as prov

    def boom(*a, **k):
        raise OSError("no git here")

    monkeypatch.setattr(prov.subprocess, "run", boom)
    assert prov.git_commit() == ""
    assert prov.stamp("x.py")["git_commit"] == ""


def test_the_reader_accepts_the_legacy_bare_list():
    assert rows_of([{"a": 1}, {"a": 2}]) == [{"a": 1}, {"a": 2}]


def test_the_reader_accepts_the_wrapped_shape():
    assert rows_of({"run": {"jobs": 4}, "rows": [{"a": 1}]}) == [{"a": 1}]
