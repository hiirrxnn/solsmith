"""The recorded digest must describe the code that ran, not the tree at write time.

`stamp()` is called when an arm finishes writing -- an hour or more after it started --
and `pipeline_digest()` reads every `solsmith/**/*.py` from disk. So an edit landing
mid-sweep makes the artefact record a digest for code that never produced it. That is
worse than a missing stamp: `results_table.py` uses exactly this field to decide whether
two arms may be placed side by side, so a wrong value asserts a comparability nobody
checked, and the cross-arm banner stays quiet.

Long runs are the norm here, so "do not touch the tree while a sweep runs" is a
convention that will eventually be broken. This makes it a mechanism instead.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

import solsmith.eval.provenance as pr

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _unfrozen(monkeypatch):
    monkeypatch.setattr(pr, "_FROZEN", None)


def test_an_unfrozen_digest_follows_the_tree(monkeypatch):
    """The default is unchanged, so anything not running a sweep still sees current code."""
    values = iter(["before", "after"])
    monkeypatch.setattr(pr, "_compute_pipeline_digest", lambda: next(values))
    assert pr.pipeline_digest() == "before"
    assert pr.pipeline_digest() == "after"


def test_freezing_pins_the_digest_for_the_rest_of_the_process(monkeypatch):
    values = iter(["the-code-that-ran", "an-edit-landed", "another-edit"])
    monkeypatch.setattr(pr, "_compute_pipeline_digest", lambda: next(values))

    assert pr.freeze_pipeline_digest() == "the-code-that-ran"
    assert pr.pipeline_digest() == "the-code-that-ran", "the digest followed a later edit"
    assert pr.stamp("run_ablation.py")["pipeline_digest"] == "the-code-that-ran", (
        "stamp() bypassed the freeze, which is the only call site that matters")


@pytest.mark.parametrize("runner", ["scripts/run_corpus.py", "scripts/run_ablation.py"])
def test_every_long_runner_freezes_before_it_starts(runner):
    """A freeze nobody calls is the same defect one level up."""
    text = (ROOT / runner).read_text()
    assert "freeze_pipeline_digest" in text, f"{runner} never freezes its digest"
    body = re.search(r"def main\(\).*?:\n(.*?)\n\S", text, re.DOTALL)
    assert body and "freeze_pipeline_digest()" in body.group(1), (
        f"{runner} imports the freeze but does not call it at the top of main(), so the "
        f"digest is still whatever the tree says when the arm finishes")


def test_a_changed_driver_flags_its_own_artefacts_and_nothing_else(tmp_path, monkeypatch):
    """`pipeline_digest` leaves the driving scripts out, so a result-changing edit to
    `run_ablation.py` -- which wipes the graph between arms and sets the warm-up passes --
    moved no digest at all. Each artefact now records its driver's hash too, and only the
    artefacts that script produced go stale when it changes."""
    import json
    import sys
    from pathlib import Path

    from solsmith.eval import provenance

    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / "scripts"))
    import results_table as rt

    monkeypatch.setattr(provenance, "_FROZEN", None)
    monkeypatch.setattr(provenance, "_FROZEN_DRIVERS", None)
    current = provenance.pipeline_digest()

    def artefact(script: str, driver: str | None) -> dict:
        run = {"script": script, "pipeline_digest": current}
        if driver is not None:
            run["driver_digest"] = driver
        return {"run": run, "rows": []}

    monkeypatch.chdir(tmp_path)
    Path("rq4").mkdir()
    ablation_ok = provenance.driver_digest("run_ablation.py")
    Path("rq4/rq4-full.json").write_text(json.dumps(artefact("run_ablation.py", ablation_ok)))
    Path("rq4/rq4-no_planner.json").write_text(
        json.dumps(artefact("run_ablation.py", "an-older-run_ablation")))
    Path("rq2.json").write_text(json.dumps(artefact("run_baseline.py", None)))
    Path("rq1-smartbugs-deterministic.json").write_text(json.dumps(
        artefact("run_corpus.py", provenance.driver_digest("run_corpus.py"))))

    stale = {name: why for name, why, _ in rt.stale_artefacts()}
    assert "rq4/rq4-full.json" not in stale
    assert stale["rq4/rq4-no_planner.json"] == "run_ablation.py changed"
    assert stale["rq2.json"] == "run_baseline.py unstamped"
    assert "rq1-smartbugs-deterministic.json" not in stale, "a driver edit leaked into RQ1"


def test_freezing_pins_the_driver_digests_too(monkeypatch):
    from solsmith.eval import provenance

    monkeypatch.setattr(provenance, "_FROZEN", None)
    monkeypatch.setattr(provenance, "_FROZEN_DRIVERS", None)
    provenance.freeze_pipeline_digest()
    before = provenance.driver_digest("run_ablation.py")
    monkeypatch.setattr(provenance, "_hash_file", lambda _p: "edited-after-freeze")
    assert provenance.driver_digest("run_ablation.py") == before
    assert provenance.stamp("run_ablation.py")["driver_digest"] == before


def test_the_stamp_records_the_settings_a_result_depends_on():
    """The LLM arm did not record which model produced it, and the feedback arms did not
    record the blacklist threshold they ran at -- so their registered command reproduced
    a different table. Both now travel with the artefact; credentials never do."""
    import json

    from solsmith.config import CONFIG
    from solsmith.eval.provenance import stamp

    st = stamp("run_corpus.py")
    assert st["config"]["llm"]["model"] == CONFIG.llm.model
    assert st["config"]["llm"]["temperature"] == CONFIG.llm.temperature
    assert st["config"]["loop"]["failure_blacklist_n"] == CONFIG.loop.failure_blacklist_n
    assert "slither-analyzer" in st["toolchain"]
    flat = json.dumps(st)
    assert "api_key" not in flat and "password" not in flat
    if CONFIG.llm.api_key:
        assert CONFIG.llm.api_key not in flat, "the API key reached an artefact"


def test_the_ablation_threshold_reaches_the_workers_and_the_stamp(monkeypatch):
    import os
    import sys
    from pathlib import Path

    from solsmith.config import CONFIG
    from solsmith.eval.provenance import stamp

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import run_ablation

    original = CONFIG.loop.failure_blacklist_n
    monkeypatch.delenv("SOLSMITH_FAILURE_BLACKLIST_N", raising=False)
    try:
        run_ablation.set_blacklist_threshold(3)
        # Spawned workers read the environment; the parent's stamp reads CONFIG.
        assert os.environ["SOLSMITH_FAILURE_BLACKLIST_N"] == "3"
        assert stamp("run_ablation.py")["config"]["loop"]["failure_blacklist_n"] == 3
    finally:
        object.__setattr__(CONFIG.loop, "failure_blacklist_n", original)
