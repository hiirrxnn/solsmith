"""`scripts/reproduce.py` regenerates exactly what the documents are built from.

Two lists describe the committed artefacts -- the staleness registry and the
orchestrator's steps -- and the day they disagree, "one command reproduces everything"
becomes false without anything failing. These keep them in step, and pin how the
orchestrator decides what may be resumed and what must be thrown away.
"""
from __future__ import annotations

import json
import sys
from fnmatch import fnmatch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import reproduce
import results_table as rt


def _outputs() -> list[str]:
    return [o for s in reproduce.steps() for o in s.outputs]


def test_every_registered_artefact_is_produced_by_some_step():
    for pattern, _how in rt.ARTEFACTS:
        assert any(fnmatch(o, pattern) for o in _outputs()), (
            f"{pattern} is registered but no reproduce step writes it")


def test_every_step_output_is_registered():
    for o in _outputs():
        assert rt.registered(o), f"reproduce writes {o}, which the staleness check ignores"


def test_steps_use_the_settings_the_registry_documents():
    """The feedback arms need the blacklist at 3 and RQ5 the rule library -- the two
    settings that had gone missing from their regeneration commands."""
    by = {s.name: " ".join(s.argv) for s in reproduce.steps()}
    assert "--blacklist-n 3" in by["rq4-feedback"] and "--blacklist-n 3" in by[
        "rq4-feedback-llm"]
    assert "--patcher deterministic" in by["rq5"]
    limit = f"--timeout {reproduce.LIMIT}"
    assert all(limit in cmd for name, cmd in by.items()
               if "run_corpus" in cmd or "run_ablation" in cmd), f"a step not at {limit}"
    # And the registry documents the same limit for every corpus and ablation artefact.
    assert all(limit in how for _pattern, how in rt.ARTEFACTS
               if "run_corpus" in how or "run_ablation" in how), f"registry not at {limit}"


def _write(path: Path, run: dict, summary: dict | None = None, **top) -> Path:
    path.write_text(json.dumps({"run": run, "summary": summary or {}, "rows": [], **top}))
    return path


def test_currency_distinguishes_what_can_be_resumed_from_what_must_go(tmp_path):
    from solsmith.eval.provenance import driver_digest, pipeline_digest

    here = {"script": "run_corpus.py", "pipeline_digest": pipeline_digest(),
            "driver_digest": driver_digest("run_corpus.py")}
    assert reproduce.status(tmp_path / "absent.json") == "missing"
    assert reproduce.status(_write(tmp_path / "a.json", here)) == "current"
    assert reproduce.status(_write(tmp_path / "b.json", {**here, "in_progress": True})) \
        == "resumable"
    assert reproduce.status(_write(tmp_path / "c.json", here, {"aborted_quota": True})) \
        == "aborted"
    assert reproduce.status(_write(tmp_path / "d.json",
                                   {**here, "pipeline_digest": "old"})) == "stale"
    assert reproduce.status(_write(tmp_path / "e.json",
                                   {**here, "driver_digest": "old"})) == "stale"


def test_a_stale_artefact_is_deleted_and_a_resumable_one_kept(tmp_path, monkeypatch):
    """Resuming from a stale file would splice two pipelines into one artefact; a
    same-code checkpoint is exactly what `--resume` exists to continue."""
    from solsmith.eval.provenance import driver_digest, pipeline_digest

    monkeypatch.setattr(reproduce, "ROOT", tmp_path)
    here = {"script": "run_corpus.py", "pipeline_digest": pipeline_digest(),
            "driver_digest": driver_digest("run_corpus.py")}
    _write(tmp_path / "old.json", {**here, "pipeline_digest": "old"})
    _write(tmp_path / "mid.json", {**here, "in_progress": True})
    step = reproduce.Step("s", ["run_corpus.py"], ["old.json", "mid.json"])
    reproduce.prepare(step, lambda _m: None)
    assert not (tmp_path / "old.json").exists()
    assert (tmp_path / "mid.json").exists()


def test_an_aborted_ablation_arm_is_deleted_so_reuse_cannot_load_it(tmp_path, monkeypatch):
    from solsmith.eval.provenance import driver_digest, pipeline_digest

    monkeypatch.setattr(reproduce, "ROOT", tmp_path)
    run = {"script": "run_ablation.py", "pipeline_digest": pipeline_digest(),
           "driver_digest": driver_digest("run_ablation.py")}
    _write(tmp_path / "arm.json", run, {"aborted_quota": True})
    step = reproduce.Step("s", ["scripts/run_ablation.py"], ["arm.json"])
    reproduce.prepare(step, lambda _m: None)
    assert not (tmp_path / "arm.json").exists()


def test_the_headline_llm_arm_is_scheduled_first():
    llm = [s.name for s in reproduce.steps() if s.llm]
    assert llm[0] == "rq1-llm"
    assert [s.name for s in reproduce.steps() if s.whole_window] == ["rq4-feedback-llm"]
