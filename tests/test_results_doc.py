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
        "a document disagrees with the corpus artefacts, or an artefact is a checkpoint "
        "that a running `scripts/reproduce.py` is still writing. Run "
        "`python scripts/results_table.py --write` once it finishes.\n\n"
        + proc.stdout + proc.stderr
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


def _results_table():
    import importlib.util
    spec = importlib.util.spec_from_file_location("results_table", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.skipif(not ARTEFACTS[0].exists(), reason="deterministic artefact not present")
def test_the_prose_around_the_tables_is_checked_too():
    """`--check` compared the generated blocks and nothing else.

    So the tables were guaranteed current and the sentences around them were not. Three
    documents said "48 repairs" beneath a generated funnel reading 63 -- including the one
    line of the demo script that gets read out loud -- and EXPERIMENTS.md said "48
    exploits demonstrably closed, 27 findings resolved" directly under that same funnel.

    This asserts the check *fires*, not merely that it passes. A guard that cannot be
    shown to fail is the defect it was written to prevent.
    """
    import json

    mod = _results_table()
    det = json.loads(ARTEFACTS[0].read_text())
    assert mod.prose_drift(det) == [], (
        "the committed docs already contradict the artefact: " f"{mod.prose_drift(det)}")

    # The headline counts repairs -- contracts with an exploit closed -- which stopped
    # equalling `verified` once a gas-only round could be accepted.
    repaired = sum(1 for r in det["rows"] if r.get("exploits_closed", 0))
    doc = ROOT / "README.md"
    original = doc.read_text()
    assert f"**{repaired} repairs" in original, "fixture phrasing has moved"
    try:
        doc.write_text(original.replace(f"**{repaired} repairs",
                                        f"**{repaired + 5} repairs", 1))
        found = mod.prose_drift(det)
    finally:
        doc.write_text(original)

    assert found, "a headline number contradicting the artefact was not caught"
    path, _line, key, said, want = found[0]
    assert path == "README.md" and key == "repaired"
    assert (said, want) == (repaired + 5, repaired)


@pytest.mark.skipif(not ARTEFACTS[0].exists(), reason="deterministic artefact not present")
def test_a_paragraph_can_opt_out_of_the_prose_check():
    """RESULTS.md legitimately says "10 verified repairs became 63" as history.

    Without an escape the only ways to keep that sentence are to weaken the check until
    it stops catching the real case, or to delete the history. The marker is paragraph-
    scoped because these sentences wrap, so the number and the marker land on different
    lines.
    """
    import json

    mod = _results_table()
    det = json.loads(ARTEFACTS[0].read_text())
    assert mod.HISTORICAL in (ROOT / "docs" / "RESULTS.md").read_text(), \
        "the historical sentence lost its marker; the check will now fail on it"
    assert mod.prose_drift(det) == []


def test_the_documented_rule_coverage_matches_the_registry():
    """RESULTS.md states the rule library's coverage as a number and a list of names.

    It is load-bearing: it is the explanation offered for 291 no-ops, and the reason the
    feedback ablation cannot price its mechanism on the deterministic arm. Adding a sixth
    rule without touching the sentence would leave a confound described at the wrong size,
    which is worse than not describing it -- a reader would take the arm's null at face
    value.
    """
    import re

    from solsmith.agents.patcher import DeterministicPatcher
    from solsmith.kg.patterns import load_patterns

    rules = set(DeterministicPatcher().rules)
    library = {p.id for p in load_patterns()}
    text = DOC.read_text()

    m = re.search(r"rules for \*\*(\d+) of the pattern library's (\d+) patterns\*\*", text)
    assert m, "RESULTS.md no longer states the rule coverage; the 291 no-ops lose their cause"
    assert (int(m.group(1)), int(m.group(2))) == (len(rules), len(library)), (
        f"RESULTS.md says {m.group(1)} of {m.group(2)}; "
        f"the registry has {len(rules)} of {len(library)}")

    named = set(re.findall(r"`([a-z_]+)`", text[m.end():m.end() + 400]))
    short = {r.split(".", 1)[1] for r in rules}
    assert short <= named, f"RESULTS.md does not name every rule: missing {sorted(short - named)}"


def test_an_arm_assembled_across_two_pipelines_is_surfaced():
    """`--resume-across-pipelines` records `spans_pipeline_states`, and until now nothing
    read it -- so an arm whose rows came from two versions of the code published its
    tables with no indication.

    Exactly the gap `aborted_quota` had, committed here two days later by the same hand.
    Reported rather than refused: the override is legitimate for an arm that needs more
    than one day of quota, and the operator asserted the diff could not change a row. This
    only stops that assertion from being invisible to a reader of the tables.
    """
    import sys
    from pathlib import Path as _P

    sys.path.insert(0, str(_P(__file__).resolve().parents[1] / "scripts"))
    import results_table as rt

    plain = {"run": {"pipeline_digest": "aaa"}, "summary": {}, "rows": []}
    spanned = {"run": {"pipeline_digest": "bbb", "spans_pipeline_states": True,
                       "resumed_from": {"pipeline_digest": "aaa"}},
               "summary": {}, "rows": []}
    assert rt.assembled({"deterministic": plain, "llm": plain}) == []
    flagged = rt.assembled({"deterministic": plain, "llm": spanned})
    assert flagged == [("llm", "aaa", "bbb")]


def test_a_plain_resume_is_not_flagged():
    """The control. A resume whose digest matched needs no note -- every row came from one
    version of the code, which is the ordinary case and must stay quiet."""
    import sys
    from pathlib import Path as _P

    sys.path.insert(0, str(_P(__file__).resolve().parents[1] / "scripts"))
    import results_table as rt

    resumed = {"run": {"pipeline_digest": "aaa", "spans_pipeline_states": False,
                       "resumed_from": {"pipeline_digest": "aaa"}},
               "summary": {}, "rows": []}
    assert rt.assembled({"llm": resumed}) == []


def test_a_two_hop_resume_does_not_collapse_to_one_digest():
    """`resumed_from` records only the immediately preceding artefact.

    The LLM arm was resumed twice: once across a digest change, once within one. The
    second resume overwrote `resumed_from.pipeline_digest` with a value equal to the
    current tree, so the note read "x -> x" -- announcing a span and then showing none,
    which is worse than silence because it looks checked.
    """
    import sys
    from pathlib import Path as _P

    sys.path.insert(0, str(_P(__file__).resolve().parents[1] / "scripts"))
    import results_table as rt

    collapsed = {"run": {"pipeline_digest": "bbb", "spans_pipeline_states": True,
                         "resumed_from": {"pipeline_digest": "bbb",
                                          "pipeline_digest_chain": ["aaa", "bbb"]}},
                 "summary": {}, "rows": []}
    assert rt.assembled({"llm": collapsed}) == [("llm", "aaa", "bbb")]


def test_a_chain_of_three_states_is_shown_in_order():
    import sys
    from pathlib import Path as _P

    sys.path.insert(0, str(_P(__file__).resolve().parents[1] / "scripts"))
    import results_table as rt

    three = {"run": {"pipeline_digest": "ccc", "spans_pipeline_states": True,
                     "resumed_from": {"pipeline_digest": "ccc",
                                      "pipeline_digest_chain": ["aaa", "bbb", "ccc"]}},
             "summary": {}, "rows": []}
    assert rt.assembled({"llm": three}) == [("llm", "aaa -> bbb", "ccc")]


def test_the_funnel_attributes_wall_clock_timeouts():
    """`compiled -> planned` is not all the pipeline's doing.

    A contract cut off at `--timeout` never reaches retrieval and is recorded at the stage
    it had got to, which is one this project owns -- so six wall-clock casualties read as
    planning failures. Exactly the attribution defect already fixed for contracts Slither
    cannot parse, which were moved out of `compiled` for the same reason.

    Generated rather than written, because the count moves with the corpus and the limit,
    and a hand-written sentence under a generated block is the drift this file exists for.
    """
    import sys
    from pathlib import Path as _P

    sys.path.insert(0, str(_P(__file__).resolve().parents[1] / "scripts"))
    import results_table as rt

    det = {
        "run": {"timeout": 300.0},
        "summary": {"funnel": {"discovered": 10, "parsed": 10, "compiled": 10,
                               "planned": 6, "patched": 4, "verified": 4}},
        "rows": [{"error": "timeout: exceeded 300s"}, {"error": "timeout: exceeded 300s"},
                 {"error": ""}, {"error": "does not compile"}],
    }
    block = rt.timeout_note(det)
    assert "2 of the 4 contracts" in block, block
    assert "300s per-contract wall-clock limit" in block


def test_a_run_with_no_timeouts_adds_no_sentence():
    """The control: the note must appear only when it has something to attribute."""
    import sys
    from pathlib import Path as _P

    sys.path.insert(0, str(_P(__file__).resolve().parents[1] / "scripts"))
    import results_table as rt

    det = {
        "run": {"timeout": 300.0},
        "summary": {"funnel": {"discovered": 4, "parsed": 4, "compiled": 4,
                               "planned": 4, "patched": 4, "verified": 4}},
        "rows": [{"error": ""}, {"error": ""}],
    }
    assert rt.timeout_note(det) == ""


def test_the_banner_fires_on_different_settings_at_the_same_digest():
    """The digest covers code and nothing else.

    Two arms can share a digest and still have been measured differently. A contract cut
    off at a 300s limit in one arm runs to completion at 900s in the other, and on this
    corpus raising the limit moved five contracts and 127 rounds. Before this, those two
    arms would have been compared with no warning at all, because the only thing checked
    was whether the code matched.
    """
    import sys
    from pathlib import Path as _P

    sys.path.insert(0, str(_P(__file__).resolve().parents[1] / "scripts"))
    import results_table as rt

    def arm(timeout):
        return {"run": {"pipeline_digest": "same", "git_commit": "c", "corpus": "x",
                        "limit": 0, "timeout": timeout, "ablation": "full"},
                "summary": {}, "rows": []}

    banner = rt.provenance_warning({"deterministic": arm(900.0), "llm": arm(300.0)})
    assert "different settings" in banner
    assert "timeout" in banner and "900.0" in banner and "300.0" in banner
    assert "different revisions" not in banner, "the code matched and must not be blamed"


def test_the_patcher_is_allowed_to_differ():
    """The control. `patcher` is the variable the comparison exists to vary, so two arms
    that differ only in it are the ordinary, correct case and must stay silent."""
    import sys
    from pathlib import Path as _P

    sys.path.insert(0, str(_P(__file__).resolve().parents[1] / "scripts"))
    import results_table as rt

    def arm(patcher):
        return {"run": {"pipeline_digest": "same", "git_commit": "c", "corpus": "x",
                        "limit": 0, "timeout": 900.0, "ablation": "full",
                        "patcher": patcher}, "summary": {}, "rows": []}

    assert rt.provenance_warning({"deterministic": arm("deterministic"),
                                  "llm": arm("llm")}) == ""


def test_the_prose_guard_watches_the_llm_headline_the_demo_reads_aloud():
    """`PROSE_CLAIMS` only ever read the deterministic artefact.

    The one sentence in `docs/DEMO.md` that is spoken to an examiner -- "Of N patches a
    real LLM produced, M changed observable behaviour for honest users" -- quotes the LLM
    arm, and no pattern covered it. It said 201 and 66 against an artefact holding 307 and
    77, in the document with the least tolerance for a stale number.
    """
    import sys
    from pathlib import Path as _P

    sys.path.insert(0, str(_P(__file__).resolve().parents[1] / "scripts"))
    import results_table as rt

    keys = {k for _, k in rt.PROSE_CLAIMS}
    assert {"llm_attempts", "llm_benign"} <= keys
    # Added 2026-09-21. Eleven further figures drifted through the guard at once when the
    # LLM arm was re-measured at the matched limit, because each was a cross-arm
    # comparison phrased in a way no pattern matched. The generator had already cleared
    # its own incomparability banner; the prose beside it still quoted the run before.
    assert {"llm_verified", "llm_noop", "det_noop", "det_rounds", "det_shipped",
            "det_refuted", "llm_shipped", "llm_refuted", "overlap_common",
            "overlap_only_rules", "overlap_only_model"} <= keys

    det = {"summary": {"funnel": {"verified": 1}, "exploits_closed": 1,
                       "findings_resolved": 1},
           "rows": [{"path": "a.sol", "rounds": 5, "accepted": 1, "exploits_closed": 1,
                     "reject_reasons": ["patcher no-op"] * 2}]}
    llm = {"rows": [{"path": "b.sol", "rounds": 9, "accepted": 2, "exploits_closed": 0,
                     "reject_reasons": ["equivalence: benign divergence"] * 3}]}
    want = rt.headline_figures(det, llm)
    assert want["llm_attempts"] == 9 and want["llm_benign"] == 3
    assert want["llm_verified"] == 2 and want["llm_noop"] == 0
    assert want["det_noop"] == 2 and want["det_rounds"] == 5
    # Disjoint verified sets, so the overlap keys must not read as agreement.
    assert want["overlap_common"] == 0
    assert want["overlap_only_rules"] == 1 and want["overlap_only_model"] == 1


def test_the_reentrancy_class_claim_is_not_mistaken_for_the_corpus_one():
    """README states the same shape of claim about the 31-contract reentrancy class,
    where the right answer is a different number. A bare `(\\d+) changed observable
    behaviour` flagged that correct sentence as drift -- and a guard that cries wolf on a
    true statement is one somebody switches off."""
    import re
    import sys
    from pathlib import Path as _P

    sys.path.insert(0, str(_P(__file__).resolve().parents[1] / "scripts"))
    import results_table as rt

    class_scoped = ("of 69 LLM patches on the reentrancy class, **26 changed observable "
                    "behaviour while still silencing the detector**")
    for pattern, key in rt.PROSE_CLAIMS:
        if key == "llm_benign":
            assert not re.search(pattern, class_scoped), pattern


def test_every_committed_artefact_is_accounted_for():
    """A committed JSON artefact the staleness check does not know about is exempt from
    it without anyone deciding so. The registry named three files while thirteen more fed
    the RQ2, RQ4 and RQ5 tables unstamped, and `--check` printed "all committed artefacts
    match the current pipeline" over all of them."""
    rt = _results_table()
    tracked = subprocess.run(["git", "ls-files", "*.json"], cwd=ROOT, capture_output=True,
                             text=True, check=True).stdout.split()
    unaccounted = [name for name in tracked
                   if name not in rt.NOT_ARTEFACTS
                   and name not in rt.HISTORICAL_ARTEFACTS
                   and not name.startswith(("tests/", "fixtures/", "bench/", "patterns/",
                                            "solsmith/", "tools/", "docs/", ".claude/"))
                   and rt.registered(name) is None]
    assert not unaccounted, (
        f"committed artefacts with no regeneration command and no stated exemption: "
        f"{unaccounted}. Add each to ARTEFACTS or HISTORICAL_ARTEFACTS in "
        f"scripts/results_table.py.")


def test_an_unstamped_artefact_is_reported_not_passed():
    """No provenance block is not the same as current. It used to be skipped, because the
    registry never looked at those files; now it must surface as `unstamped`."""
    import json
    import os
    import tempfile

    rt = _results_table()
    with tempfile.TemporaryDirectory() as tmp:
        cwd = os.getcwd()
        os.chdir(tmp)
        try:
            Path("rq2.json").write_text(json.dumps([{"arm": "joint"}]))
            stale = rt.stale_artefacts()
        finally:
            os.chdir(cwd)
    assert ("rq2.json", "unstamped") in [(n, d) for n, d, _ in stale]


def test_seed_sensitivity_reads_the_recorded_seed_and_reports_the_range(tmp_path, monkeypatch):
    """The seed shown must be the one the run recorded, not the one its filename claims:
    a file renamed or produced under the wrong environment would otherwise be tabulated
    as a sample of a seed it never used."""
    import json

    rt = _results_table()
    monkeypatch.chdir(tmp_path)
    (tmp_path / "seed-sensitivity").mkdir()

    def arm(seed: str, verified: int, vacuous: int) -> dict:
        reasons = ["equivalence: exploit not closed"] * vacuous
        return {"run": {"config": {"verify": {"fuzz_seed": seed}}},
                "rows": [{"accepted": verified, "reject_reasons": reasons}]}

    (tmp_path / "seed-sensitivity" / "seed-0x1.json").write_text(json.dumps(arm("0x1", 22, 12)))
    # Named for one seed, recorded under another: the table must show the recorded one.
    (tmp_path / "seed-sensitivity" / "seed-0x2.json").write_text(json.dumps(arm("0x9", 21, 14)))
    block = rt.seed_sensitivity_block()
    assert "| `0x1` | 22 | 12 |" in block
    assert "`0x9`" in block and "`0x2`" not in block
    assert "ranges **21–22**" in block and "refutations **12–14**" in block


def test_the_llm_variance_table_separates_stable_repairs_from_lucky_ones(tmp_path, monkeypatch):
    """Four runs of one arm: the range, and repairs present in every run against any."""
    import json

    mod = _results_table()

    def arm(paths_repaired):
        rows = [{"path": p, "accepted": 1 if ok else 0, "exploits_closed": 1 if ok else 0,
                 "rounds": 2, "reject_reasons": [], "prompt_tokens": 10,
                 "completion_tokens": 5} for p, ok in paths_repaired]
        return {"run": {}, "rows": rows}

    monkeypatch.chdir(tmp_path)
    (tmp_path / "rq4a").mkdir()
    (tmp_path / "llm-variance").mkdir()
    (tmp_path / "rq4a" / "llm.json").write_text(json.dumps(arm([("a", 1), ("b", 1), ("c", 0)])))
    (tmp_path / "llm-variance" / "llm-rep1.json").write_text(
        json.dumps(arm([("a", 1), ("b", 0), ("c", 1)])))
    out = mod.llm_variance_block()
    assert "repairs **2–2** contracts" in out
    assert "**1** are repaired in every run and 3 in at least one" in out
