"""Corpus-scale aggregation.

The funnel is the reportable artefact here, so the thing worth pinning is that each
stage is attributed to the component that actually failed. Blaming the patcher for a
contract Slither could not parse would overstate exactly the number the thesis is least
entitled to claim.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dataclasses import fields as dataclass_fields

from scripts.run_corpus import ContractRow, _bucket, summarise


def _row(**kw) -> dict:
    base = ContractRow(path=kw.pop("path", "a.sol"))
    for k, v in kw.items():
        setattr(base, k, v)
    return base.__dict__


# ───────────────────────────────────────────── rejection buckets

def test_rejection_reasons_collapse_to_comparable_causes():
    assert _bucket("patcher returned the source unchanged") == "patcher no-op"
    assert _bucket("patched contract does not compile: ['x']") == "compile"
    assert _bucket("tests regressed: test_foo") == "tests"
    # The real summary, which ends in a count named `unchanged`.
    assert _bucket("introduced a finding: introduced=1 (high/med=1), resolved=1, "
                   "unchanged=19") == "new finding"
    assert _bucket("equivalence not established: mode=STRICT") == "equivalence: other"


def test_the_no_op_bucket_still_carries_a_diagnostic_when_it_is_our_fault():
    """The no-op branch in `optimise` must consume `PatchResult.unusable`.

    A wiring guard, not a behaviour test: exercising the branch end to end needs a
    Foundry project and a live patcher, and the branch itself is three lines. What it
    pins is the thing that actually broke -- `_result` distinguishes a truncated
    response from one holding no complete Solidity, and the consumer read only
    `result.source`, so the distinction was computed and discarded.

    The reason string is asserted *unchanged* on purpose. It is the key `_bucket` maps
    to `patcher no-op` above and the corpus tables read by name; fixing the diagnostic
    by renaming the bucket would silently reset every comparison that quotes it.
    """
    src = (Path(__file__).resolve().parents[1] / "solsmith" / "optimise.py").read_text()
    branch = src.split("patcher returned the source unchanged", 1)[1][:1200]
    assert "result.unusable" in branch, (
        "the no-op branch no longer reads the diagnostic; a truncated LLM response is "
        "again indistinguishable from a model that declined to change anything")
    assert "report.notes.append" in branch, (
        "the diagnostic is read but not recorded, so it reaches no artefact")
    assert _bucket("patcher returned the source unchanged") == "patcher no-op"


def test_the_two_halves_of_an_equivalence_failure_are_not_the_same_result():
    """They mean opposite things, and one of them is the contribution.

    A benign divergence says the patch is wrong. An undivergent adversary says the patch
    is *vacuous* -- behaviour-preserving but leaving the exploit open -- which is the
    existential half of the obligation and the thing no prior system checks. Counting
    them together hid the finding that the LLM patcher attempts 74 rounds to the
    deterministic patcher's 26 and verifies exactly the same six contracts.
    """
    assert _bucket("equivalence not established: mode=STRICT tier=T2_FUZZ "
                   "benign_equiv=False") == "equivalence: benign divergence"
    assert _bucket("equivalence not established: mode=CONDITIONAL tier=T2_FUZZ "
                   "benign_equiv=True adversarial_divergent=False") \
        == "equivalence: exploit not closed"


def test_an_inconclusive_verification_is_not_a_verdict():
    """tier=NONE means no tier concluded -- infrastructure, not evidence either way.

    Reading it as "the patch was wrong" is how a harness that would not compile passed
    for a corpus-wide claim about patch quality.
    """
    assert _bucket("equivalence not established: mode=STRICT tier=NONE "
                   "benign_equiv=False") == "equivalence: inconclusive"
    assert _bucket("no gas improvement: deploy=+600") == "no gas win"


def test_an_accepted_round_has_no_rejection_bucket():
    assert _bucket("") == "accepted"


def test_an_unrecognised_reason_is_kept_rather_than_dropped():
    assert _bucket("something new went wrong") == "other"


# ───────────────────────────────────────────── funnel

def test_the_funnel_is_cumulative():
    """Reaching a later stage implies passing every earlier one, so counts must be
    monotonically non-increasing down the funnel or the table is unreadable."""
    rows = [_row(stage="verified"), _row(stage="planned"),
            _row(stage="compiled"), _row(stage="discovered")]
    f = summarise(rows)["funnel"]
    order = ["discovered", "parsed", "compiled", "planned", "patched", "verified"]
    counts = [f[s] for s in order]
    assert counts == sorted(counts, reverse=True)
    assert f["discovered"] == 4
    assert f["verified"] == 1


def test_a_contract_that_never_parsed_is_not_counted_as_planned():
    f = summarise([_row(stage="discovered")])["funnel"]
    assert f["discovered"] == 1 and f["parsed"] == 0 and f["planned"] == 0


# ───────────────────────────────────────────── outcome shares

def test_joint_requires_a_gas_win_and_no_security_regression():
    win = _row(stage="verified", accepted=1, runtime_delta=-188,
               findings_before=3, findings_after=2)
    regressed = _row(stage="verified", accepted=1, runtime_delta=-188,
                     findings_before=2, findings_after=4)
    m = summarise([win, regressed])
    assert m["joint_share"] == 0.5
    assert m["gas_win_share"] == 1.0


def test_an_unverified_contract_contributes_no_gas_saving():
    """Only accepted rounds are banked; a rejected patch leaves the source untouched."""
    m = summarise([_row(stage="planned", rounds=2, accepted=0, runtime_delta=-500)])
    assert m["total_runtime_saved"] == 0
    assert m["verified_share"] == 0.0


def test_verified_of_planned_ignores_contracts_that_never_planned():
    """The rate that isolates patch generation from everything upstream of it."""
    m = summarise([_row(stage="verified", rounds=1, accepted=1),
                   _row(stage="planned", rounds=1, accepted=0),
                   _row(stage="discovered")])
    assert m["verified_of_planned"] == 0.5
    assert m["verified_share"] == 1 / 3


def test_exploits_closed_and_tiers_are_totalled():
    m = summarise([_row(stage="verified", accepted=2, exploits_closed=1,
                        tiers=["T2_FUZZ", "T3_SYMBOLIC"]),
                   _row(stage="verified", accepted=1, exploits_closed=1,
                        tiers=["T2_FUZZ"])])
    assert m["exploits_closed"] == 2
    assert m["tiers"] == {"T2_FUZZ": 2, "T3_SYMBOLIC": 1}


def test_an_empty_run_does_not_divide_by_zero():
    m = summarise([])
    assert m["n"] == 0 and m["joint_share"] == 0.0


# ───────────────────────────────────────── an unrun experiment is not a result

def test_repeated_quota_errors_are_recognised():
    """An exhausted key produces a complete results file of zeros -- every stage 0%,
    every class 0% verified -- which reads exactly like a catastrophic failure of the
    method rather than an experiment that never ran. That is the most dangerous shape a
    bug can take here, because the output is a table someone might put in a thesis."""
    from scripts.run_corpus import quota_exhausted

    q = {"error": "RuntimeError: daily free-tier quota exhausted for model 'x'"}
    assert quota_exhausted([q, q, q])
    assert not quota_exhausted([q, q])


def test_ordinary_failures_do_not_abort_the_run():
    """A contract Slither cannot parse is a corpus property and the run should continue."""
    from scripts.run_corpus import quota_exhausted

    other = {"error": "slither could not parse this contract (AssertionError)"}
    q = {"error": "RuntimeError: daily free-tier quota exhausted for model 'x'"}
    assert not quota_exhausted([q, q, other])
    assert not quota_exhausted([{"error": ""}] * 5)


def test_actor_blindness_is_undecided_not_a_failed_repair():
    """"original was not exploitable" and "patched remains exploitable" are opposites.

    The first means the actor could not reach the bug, so nothing was learned about the
    repair. The second means the actor did reach it and the repair failed to close it.
    Reporting both as "exploit not closed" attributes actor blindness to repairs -- 116
    rejections on this corpus wearing the wrong label, against a measured actor reach of
    only 34-35% on the classes concerned.
    """
    assert _bucket("equivalence not established: mode=CONDITIONAL tier=T2_FUZZ "
                   "benign_equiv=True adversarial_divergent=False "
                   "adversarial_blind=True") == "equivalence: actor blind (undecided)"
    assert _bucket("equivalence not established: mode=CONDITIONAL tier=T2_FUZZ "
                   "benign_equiv=True adversarial_divergent=False") \
        == "equivalence: exploit not closed"


def test_a_timeout_is_recorded_as_its_own_outcome():
    """`--timeout` was accepted and never applied, so one pathological contract could
    stall a whole sweep -- a single file held a 143-contract run for over an hour after
    the other 142 had finished, and the run looked hung rather than slow."""
    import inspect

    from scripts import run_corpus

    src = inspect.getsource(run_corpus.run_one)
    assert "_alarm_after(timeout)" in src, "the timeout argument is still ignored"
    assert "_Timeout" in src
    # and it must be cancelled, or the alarm leaks into the next contract on the worker
    assert "alarm.set()" in src


def test_the_alarm_interrupts_a_blocked_call_and_a_cancelled_one_never_fires():
    import signal
    import time as _t

    import pytest

    from scripts.run_corpus import _alarm_after

    class Fired(Exception):
        pass

    def _fire(signum, frame):
        raise Fired

    previous = signal.signal(signal.SIGALRM, _fire)
    try:
        alarm = _alarm_after(0.3)
        start = _t.monotonic()
        with pytest.raises(Fired):
            _t.sleep(5)
        assert _t.monotonic() - start < 3
        alarm.set()

        cancelled = _alarm_after(0.3)
        cancelled.set()
        _t.sleep(1.2)                      # would have fired by now
    finally:
        signal.signal(signal.SIGALRM, previous)


def test_durations_and_the_limit_count_awake_time_only():
    """A sweep that sleeps must not file its in-flight contracts as timeouts, nor bill
    the sleep to RQ6's cost per repair."""
    import inspect

    from scripts import run_corpus

    run_one = inspect.getsource(run_corpus.run_one)
    assert "t0 = time.monotonic()" in run_one
    assert "row.seconds = time.monotonic() - t0" in run_one
    assert "setitimer" not in run_one
    assert "deadline = time.monotonic() + seconds" in inspect.getsource(run_corpus._alarm_after)


# ───────────────────────────────────────────── comparable errors

def test_scratch_directories_are_scrubbed_before_the_error_is_truncated():
    """Found by diffing a 12-contract slice against banked rows to prove an edit moved
    nothing: 11 matched, and the 12th "differed" only in a `mkdtemp` suffix. Worse, the
    path consumed a third of the 300-character budget and the compiler's reason was the
    part truncated away."""
    import os
    import tempfile

    from scripts.run_corpus import scrub_scratch

    root = tempfile.gettempdir()
    reason = "Error: Source file requires different compiler version"
    a = f"RuntimeError: solc failed for X: {root}/tmpab12cd34/X.sol:7:1: {reason}"
    b = f"RuntimeError: solc failed for X: {root}/tmpzz99yy88/X.sol:7:1: {reason}"
    assert scrub_scratch(a) == scrub_scratch(b), "two runs of one failure must compare equal"
    assert "<scratch>/X.sol" in scrub_scratch(a)
    assert reason in scrub_scratch(a)[:300]

    # macOS resolves the temp root through /private; errors carry either spelling.
    real = os.path.realpath(root)
    c = f"forge snapshot wrote no file at {real}/solsmith-opt-q1w2e3r4/project/.gas-snapshot"
    assert scrub_scratch(c) == "forge snapshot wrote no file at <scratch>/project/.gas-snapshot"


def test_paths_outside_the_temp_root_are_left_alone():
    """The corpus path is the one path in an error worth keeping."""
    from scripts.run_corpus import scrub_scratch

    msg = "cannot locate corpus/smartbugs/reentrancy/simple_dao.sol"
    assert scrub_scratch(msg) == msg


def test_spliced_rounds_reach_the_row_and_the_summary():
    """A mechanism that fires must be countable from the artefact, or its effect can only
    be inferred from a verified count that many other things also move."""
    rows = [_row(path="a.sol", spliced=2), _row(path="b.sol", spliced=1), _row(path="c.sol")]
    assert summarise(rows)["spliced"] == 3
    src = (Path(__file__).resolve().parents[1] / "scripts" / "run_corpus.py").read_text()
    assert "row.spliced = sum(r.spliced for r in report.rounds)" in src


def test_rejections_keep_their_text_not_only_their_bucket():
    """The bucket said "tests" for four correct repairs; the text would have said
    `tests regressed: <parse>` and answered the question without a re-run."""
    assert "reject_details" in {f.name for f in dataclass_fields(ContractRow)}
    src = (Path(__file__).resolve().parents[1] / "scripts" / "run_corpus.py").read_text()
    assert 'row.reject_details = [scrub_scratch(f"{r.function}: {r.reason}")[:DETAIL_CHARS]' in src


def test_a_detail_keeps_its_verdict_tags_behind_a_long_signature():
    """At 160 characters the tags that bucket a refusal were the part cut off."""
    from scripts.run_corpus import DETAIL_CHARS
    from solsmith.kg.schema import EquivalenceMode
    from solsmith.verify.equivalence import EquivalenceReport, Outcome, Tier, TierResult

    eq = EquivalenceReport(mode=EquivalenceMode.CONDITIONAL,
                           tiers=[TierResult(Tier.T2_FUZZ, Outcome.VIOLATED)],
                           benign_equivalent=False, adversarial_divergent=None,
                           adversarial_blind=True, locked_out=True)
    reason = f"equivalence not established: {eq.summary()}"
    detail = f"IntegerOverflowMultiTxMultiFuncFeasible.run(uint256,uint256): {reason}"
    assert _bucket(detail[:DETAIL_CHARS]) == _bucket(reason)
    assert detail[:DETAIL_CHARS].endswith("locked_out=True")
