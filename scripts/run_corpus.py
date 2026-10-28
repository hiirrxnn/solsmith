#!/usr/bin/env python3
"""RQ1 at corpus scale: run `optimise` over many contracts and aggregate.

    python scripts/run_corpus.py --corpus corpus/smartbugs/reentrancy --jobs 4
    python scripts/run_corpus.py --corpus corpus/smartbugs --limit 40 --out rq1.json

Every result so far has come from a handful of contracts chosen because they exercise a
specific mechanism. That is the right way to debug a pipeline and the wrong way to claim
it works. This runs the whole thing, unattended, over contracts nobody picked.

**The funnel is the point.** A single headline rate hides where a real corpus actually
defeats the tool, and on legacy code most of the loss happens long before any patch is
attempted -- a contract that does not compile under any installed solc never reaches
retrieval, and reporting only "accepted / total" would silently blame the patcher for it.
So each stage is counted separately:

    discovered -> parsed -> compiled -> planned -> patched -> verified

Wall clock is dominated by Foundry: a compile plus a fuzz campaign per round, per
contract. `--jobs` runs contracts in separate processes, each in its own scratch project,
which is safe because nothing is shared but the read-only corpus index.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import as_completed
from dataclasses import dataclass, field
from dataclasses import fields as dataclass_fields
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.eval.ablation import get as get_ablation
from solsmith.eval.provenance import (
    effective_config,
    freeze_pipeline_digest,
    pipeline_digest,
    rows_of,
    stamp,
)
from solsmith.kg.corpus import label_for
from solsmith.paths import ESS_PRIORS, KG_INDEX
from solsmith.workers import worker_pool

# Settings that decide a result, compared on resume. Not the Neo4j address or the retry
# budget: those change how a run is carried out, not what it measures.
DECIDING = {"llm": ("base_url", "model", "temperature", "max_tokens", "reasoning_effort"),
            "loop": None, "verify": None}


def config_drift(prior: dict | None, current: dict) -> dict[str, tuple]:
    """`section.key -> (was, now)` for every deciding setting that differs.

    An artefact written before settings were recorded has no `config`; nothing can be
    compared, so nothing is reported -- the digest check still applies to it.
    """
    if not prior:
        return {}
    out: dict[str, tuple] = {}
    for section, keys in DECIDING.items():
        was, now = prior.get(section) or {}, current.get(section) or {}
        for key in (keys or sorted(set(was) | set(now))):
            if was.get(key) != now.get(key):
                out[f"{section}.{key}"] = (was.get(key), now.get(key))
    return out


def scrub_scratch(message: str) -> str:
    """Replace per-run temporary directories in a message with `<scratch>`.

    Every error the pipeline raises from inside a Foundry project names its absolute
    path, and that path is a fresh `mkdtemp` per contract:

        forge snapshot wrote no file at /private/var/folders/p_/.../T/solsmith-opt-z112sf8p/...

    Two consequences, and the second was the worse one. The same failure recorded on two
    runs compared unequal, so a field-by-field diff meant to show that a pipeline edit
    moved no row reported a difference that was only a random suffix. And errors are
    truncated to 300 characters, of which the path consumed about a hundred -- so the
    artefact kept the directory name and cut off the compiler's actual reason.

    Scrubbed before truncation, for that reason. Both spellings of the temp root are
    matched because macOS reports `/var/folders/...` and resolves it to
    `/private/var/folders/...`, and errors carry either depending on who formatted them.
    """
    roots = {tempfile.gettempdir().rstrip("/"),
             os.path.realpath(tempfile.gettempdir()).rstrip("/")}
    for root in sorted(roots, key=len, reverse=True):
        message = re.sub(re.escape(root) + r"/[^/\s:'\"]+", "<scratch>", message)
    return message


@dataclass
class ContractRow:
    path: str
    label: str = ""
    stage: str = "discovered"          # furthest stage reached
    error: str = ""
    contract: str = ""
    rounds: int = 0
    accepted: int = 0
    runtime_delta: int = 0
    deploy_delta: int | None = None
    findings_before: int = 0
    findings_after: int = 0
    resolved: list[str] = field(default_factory=list)
    tiers: list[str] = field(default_factory=list)
    # What each accepted round applied, as "function: pattern, pattern". The lock-out
    # found on 2026-09-28 could not be counted across the corpus because nothing recorded
    # which repairs used an owner check -- an audit needs the patterns, not the tally.
    accepted_patterns: list[str] = field(default_factory=list)
    exploits_closed: int = 0
    reject_reasons: list[str] = field(default_factory=list)
    # The same rejections, unbucketed: `function: reason`, scrubbed and cut to 160
    # characters. The bucket alone said "tests" for four correct repairs one seed's run
    # rejected; the text would have said `tests regressed: <parse>` -- forge had failed to
    # report, not the patch -- and answered the question without re-running anything.
    reject_details: list[str] = field(default_factory=list)
    seconds: float = 0.0
    ablation: str = "full"
    # Rounds this arm accepted that the full oracle refutes. Zero on the full system by
    # construction; on `no_outer_loop` it is the measurement.
    unsound: int = 0
    # Accepted rounds the oracle could not decide. Kept apart from `unsound` because a
    # harness that would not compile is infrastructure, not a finding about the patch.
    unchecked: int = 0
    # Measurements this contract could not take, carried rather than dropped.
    notes: list[str] = field(default_factory=list)
    # RQ6's other half. `OptimiseReport` counted these and `ContractRow` dropped them, so
    # no corpus run had a token column and USD could not be derived for one -- a metric
    # declared, priced in `eval/cost.py`, and never carried to the artefact.
    prompt_tokens: int = 0
    completion_tokens: int = 0
    usd_cost: float | None = None
    # Rounds whose plan contained a CONFLICTS_WITH pair. Zero unless the planner is off.
    conflicts_ignored: int = 0
    # Rounds whose LLM reply was one function, spliced into place rather than discarded.
    spliced: int = 0
    # Pattern-rounds the contextual blacklist removed. Distinguishes an ablation that
    # changed nothing from one whose mechanism never fired -- see RoundOutcome.blacklisted.
    blacklisted: int = 0
    # Trial admissions, counted the same way and for the same reason -- see
    # RoundOutcome.on_trial. `blacklisted` without this cannot distinguish an exclusion
    # that cost a candidate from one the floor handed straight back.
    on_trial: int = 0
    on_trial_floor: int = 0
    # Which patterns, not how many. Three times now a question about this mechanism could
    # not be answered from its own artefact -- whether it had fired, whether the floor
    # handed back everything it excluded, and which pattern an exclusion actually removed.
    # A count answers none of them; the diagnosis for the six repairs the blacklist once
    # cost had to be reconstructed from the patcher's rule registry instead.
    blacklisted_patterns: dict = field(default_factory=dict)
    on_trial_patterns: dict = field(default_factory=dict)

    @property
    def improved_gas(self) -> bool:
        return self.runtime_delta < 0

    @property
    def improved_security(self) -> bool:
        return self.findings_after < self.findings_before

    @property
    def joint(self) -> bool:
        """Gas fell, findings did not rise, and something was verified."""
        return (self.accepted > 0 and self.improved_gas
                and self.findings_after <= self.findings_before)


class _Timeout(Exception):
    pass


def _alarm_after(seconds: float):
    """SIGALRM to this process once `seconds` of *awake* time have passed.

    `setitimer(ITIMER_REAL)` and `time.time()` count wall-clock time, and a campaign runs
    for days on a laptop. On 2026-10-12 the machine went into low-power sleep at 1%
    battery for eight hours in the middle of a sweep; every contract in flight would
    have been filed as a timeout, and `seconds` -- what RQ6's cost per repair is computed
    from -- would have carried the eight hours. `time.monotonic` is `mach_absolute_time`
    here, which stops while the machine sleeps, so the limit and the duration both count
    only time the pipeline could have been working.

    A thread watches the monotonic deadline and signals the main thread, which is where
    the handler runs; SIGALRM interrupts a blocked `forge` call exactly as the timer did.
    Returns the event that cancels it.
    """
    import os
    import signal
    import threading

    deadline = time.monotonic() + seconds
    stop = threading.Event()

    def _watch() -> None:
        while not stop.wait(0.5):
            if time.monotonic() >= deadline:
                os.kill(os.getpid(), signal.SIGALRM)
                return

    threading.Thread(target=_watch, daemon=True).start()
    return stop


def run_one(path_str: str, patcher: str, timeout: float,
            ablation: str = "full", graph: bool = False) -> dict:
    """Run the pipeline on one contract. Never raises: a crash is a datum.

    `timeout` was accepted and never applied, so a single pathological contract could
    stall a whole corpus run: one file held a 143-contract sweep for over an hour after
    the other 142 had finished, and the run appeared hung rather than slow. A wall-clock
    alarm bounds each contract and records the overrun as the datum it is -- counted in
    awake time (`_alarm_after`), so a machine that sleeps mid-sweep does not turn the
    contracts in flight into timeouts.
    """
    import signal

    from solsmith.optimise import optimise

    # Built inside the worker: a Neo4j driver holds sockets and cannot cross a process
    # boundary by pickle. Without a graph the pipeline runs exactly as before -- which is
    # what every committed corpus artefact was measured with, since this runner had no
    # way to attach one until the `no_feedback` arm needed it.
    store = None
    if graph:
        from solsmith.kg.store import GraphStore

        store = GraphStore()

    path = Path(path_str)
    row = ContractRow(path=path_str, label=label_for(path), ablation=ablation)
    t0 = time.monotonic()
    alarm = None

    def _fire(signum, frame):
        raise _Timeout(f"exceeded {timeout:.0f}s")

    # SIGALRM interrupts whatever the worker is blocked in, including a `forge` call,
    # which is exactly where these runs stall.
    if timeout > 0 and hasattr(signal, "SIGALRM"):
        signal.signal(signal.SIGALRM, _fire)
        alarm = _alarm_after(timeout)
    try:
        report = optimise(path, patcher_kind=patcher,
                          index_path=KG_INDEX,
                          priors_path=ESS_PRIORS,
                          store=store, ablation=ablation)
        row.stage = "patched" if report.rounds else "compiled"
        row.contract = report.contract
        row.rounds = len(report.rounds)
        row.accepted = len(report.accepted_rounds)
        row.runtime_delta = report.total_runtime_delta
        if report.deploy_before is not None and report.deploy_after is not None:
            row.deploy_delta = report.deploy_after - report.deploy_before
        row.findings_before = report.findings_before
        row.findings_after = report.findings_after
        row.resolved = [r for r in report.resolved if r]
        row.tiers = [r.tier for r in report.accepted_rounds if r.tier]
        row.accepted_patterns = [f"{r.function}: {', '.join(r.patterns)}"
                                 for r in report.accepted_rounds]
        row.exploits_closed = sum(bool(r.adversarial_divergent)
                                  for r in report.accepted_rounds)
        row.reject_reasons = [_bucket(r.reason) for r in report.rounds if not r.accepted]
        row.reject_details = [scrub_scratch(f"{r.function}: {r.reason}")[:DETAIL_CHARS]
                              for r in report.rounds if not r.accepted]
        row.unsound = len(report.unsound_rounds)
        # Things that went wrong without failing the contract -- an analyser that could
        # not answer, most often. They belong in the artefact: a run whose findings
        # column is "not determined" must not read as "no findings".
        row.notes = [scrub_scratch(n) for n in report.notes]
        row.prompt_tokens = report.prompt_tokens
        row.completion_tokens = report.completion_tokens
        # `None` where the model is unpriced, `0.0` where no tokens were spent. The
        # deterministic arm really is free; an unpriced model is unknown.
        row.usd_cost = report.usd_cost
        row.unchecked = len(report.unchecked_rounds)
        row.conflicts_ignored = sum(r.conflict_ignored for r in report.rounds)
        row.spliced = sum(r.spliced for r in report.rounds)
        # From the report, not the rounds: a contract whose every candidate was
        # blacklisted produces no rounds, and summing over rounds reported zero for
        # exactly the contracts the mechanism shut out.
        row.blacklisted = len(report.blacklisted)
        row.on_trial = len(report.on_trial)
        row.on_trial_floor = len(report.on_trial_floor)
        row.blacklisted_patterns = dict(Counter(report.blacklisted))
        row.on_trial_patterns = dict(Counter(report.on_trial))
        if row.rounds:
            row.stage = "planned"
        if row.accepted:
            row.stage = "verified"
    except _Timeout as exc:
        row.error = scrub_scratch(f"timeout: {exc}")
        row.stage = "compiled"
    except Exception as exc:                                  # noqa: BLE001
        import traceback

        row.error = scrub_scratch(f"{type(exc).__name__}: {exc}")[:300]
        frames = traceback.format_exc()
        # Distinguishing these matters: "does not compile" is a corpus property, a fault
        # raised inside Slither is a third-party parser limit, and neither is a failure
        # of anything this project contributes. Classifying on the message alone put a
        # bare `AssertionError` thrown deep inside slithir into the wrong bucket, because
        # it carries no text at all -- so the origin is what decides.
        low = row.error.lower()
        # `SlitherUnavailable` is raised by *our* wrapper, so its traceback never
        # contains `/slither/` and the origin test below cannot see it. It still means
        # exactly what that test is for: Slither could not analyse this contract. Without
        # this, the two SmartBugs files Slither has never been able to parse moved from
        # `discovered` to `compiled` -- attributing a third-party parser limit to a stage
        # this project owns.
        if type(exc).__name__ == "SlitherUnavailable" or "/slither/" in frames \
                or "slithir" in frames:
            row.stage = "discovered"
            row.error = f"slither could not parse this contract ({type(exc).__name__})"
        elif "does not compile" in low or "no functions extracted" in low or "cannot locate" in low:
            row.stage = "parsed"
        else:
            row.stage = "compiled"
    finally:
        if store is not None:
            store.close()
        # Cancelled, or the alarm leaks into the next contract on this worker.
        if alarm is not None:
            alarm.set()
    row.seconds = time.monotonic() - t0
    return row.__dict__


# How much of a rejection's text the artefact keeps. 160 cut 40 of 561 details in
# October's rule-library arm, and what it cut was the verdict tags (`adversarial_blind`,
# `locked_out`) behind a long signature: the part that says which way the round went.
DETAIL_CHARS = 400


def _bucket(reason: str) -> str:
    """Collapse a rejection message to a comparable category.

    `equivalence` is split, because the two halves mean opposite things and lumping
    them hides the finding. On the reentrancy class the LLM patcher attempted 74 rounds
    to the deterministic patcher's 26 and both verified the same six contracts -- so the
    interesting question is entirely *why* the other 68 were refused:

      benign divergence  the patch changed observable behaviour on honest input. The
                         patch is wrong and the verifier is doing its job.
      exploit not closed the patch is behaviour-preserving but leaves the exploit open:
                         a vacuous repair, which is the existential half of the
                         obligation and the thing no prior system checks.
      inconclusive       no tier reached a verdict. That is infrastructure, not a
                         result, and must not be read as either of the above.
    """
    r = reason.lower()
    if "equivalence not established" in r:
        if "tier=none" in r:
            return "equivalence: inconclusive"
        # Before benign divergence, which it is a case of: the patch refused an ordinary
        # call the original served. Counted apart because the narrowing relation let
        # these through until 2026-09-28, so this bucket is that defect's size.
        if "locked_out=true" in r:
            return "equivalence: honest caller locked out"
        if "benign_equiv=false" in r:
            return "equivalence: benign divergence"
        if "adversarial_blind=true" in r:
            # The actor never exploited the *original*, so the round is undecided. It is
            # not evidence about the repair, and counting it as one turns an actor's
            # blind spot into a claim about patch quality.
            return "equivalence: actor blind (undecided)"
        if "adversarial_divergent=false" in r:
            return "equivalence: exploit not closed"
        return "equivalence: other"
    for needle, label in (
        # Before "unchanged": tier 1's own reason ends `..., unchanged=19`, so every
        # finding a patch introduced was filed as a patcher no-op -- 19 of the LLM arm's
        # rounds where the static tier caught a regression, invisible in the funnel.
        ("introduced a finding", "new finding"),
        ("unchanged", "patcher no-op"),
        ("does not compile", "compile"),
        ("tests regressed", "tests"),
        ("no gas improvement", "no gas win"),
        # Its own bucket, not "other". This is the toolchain declining to measure a
        # patch -- `forge inspect` exiting non-zero on the patched source -- which is
        # neither a fault in the patch nor a verdict about it, and lumping it with
        # "other" makes an infrastructure limit read as an unclassified rejection.
        ("measurement failed", "measurement failed"),
    ):
        if needle in r:
            return label
    return "other" if reason else "accepted"


QUOTA_MARKER = "daily free-tier quota exhausted"


def quota_exhausted(rows: list[dict], threshold: int = 3) -> bool:
    """Whether the run is producing quota errors rather than results.

    An exhausted daily quota yields a complete results file of zeros -- every stage 0%,
    every class 0% verified -- which reads exactly like a catastrophic failure of the
    method rather than an experiment that never ran. That is the most dangerous shape a
    bug can take here, because the output is a table someone might put in a thesis.

    Three consecutive contracts failing this way is not a corpus property; it means the
    key is spent, and every remaining contract will fail identically.
    """
    recent = [r for r in rows[-threshold:] if QUOTA_MARKER in (r.get("error") or "")]
    return len(recent) >= threshold


def write_artefact(out: Path, run: dict, summary: dict, rows: list[dict], *,
                   in_progress: bool) -> None:
    """Write the artefact, atomically, and say whether the run is still going.

    A corpus arm used to be written exactly once, at the end. A run interrupted before
    that -- killed, crashed, or a session ending under it -- left nothing at all: 123 of
    143 contracts and several hours of LLM quota evaporated on 2026-09-18 because the
    process was stopped twenty contracts from the finish. `--resume` cannot help when
    there is no file to resume from.

    So every completed contract rewrites it. The cost is one `json.dumps` of a few hundred
    kilobytes against a contract that took tens of seconds to measure.

    Two details that are the whole point:

    **Atomic.** Written to a sibling `.tmp` and renamed, because the failure this exists
    to survive is the process dying, and dying midway through `write_text` would replace a
    good checkpoint with a truncated one.

    **`in_progress`.** A checkpoint holding 123 rows is otherwise indistinguishable from a
    complete run over 123 contracts -- the exact "looks finished and is not" shape that
    `aborted_quota` was added for. It is true on every checkpoint and false only on the
    final write, and `results_table.py` refuses to publish while it is set.
    """
    payload = {"run": {**run, "in_progress": in_progress},
               "summary": summary, "rows": rows}
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, default=str))
    tmp.replace(out)


def resumable(out: Path, files: list[Path]) -> tuple[list[dict], list[Path], dict | None]:
    """Rows worth keeping from a previous run, the files still to do, and its provenance.

    One day's free-tier quota buys roughly 128 of the 143 SmartBugs contracts under the
    LLM patcher, so that arm cannot be measured in a single day -- and had no way to be
    finished across two, because `--out` was rewritten from scratch every time. The arm
    sat permanently stale as a result. This is how it gets finished.

    Two rules keep a resumed artefact honest rather than merely complete.

    **A quota casualty is not a result.** Rows whose error carries `QUOTA_MARKER` are
    dropped and re-run. Keeping them would bake the spent key into the artefact as though
    the contract had been measured and failed, which is the shape `quota_exhausted`
    exists to refuse.

    **Rows measured by different code do not belong in one artefact.** The caller compares
    the returned provenance against `pipeline_digest()` and refuses on a mismatch. That
    field exists to stop two pipeline states being averaged into one column, and resuming
    across an edit is the easiest imaginable way to do it by accident.
    """
    if not out.exists():
        return [], list(files), None
    payload = json.loads(out.read_text())
    prior = payload.get("run") if isinstance(payload, dict) else None
    keep = [r for r in rows_of(payload)
            if QUOTA_MARKER not in (r.get("error") or "")]
    # Checked here rather than discovered inside `summarise`, where a row missing a field
    # surfaces as `KeyError: 'stage'` from inside a Counter comprehension and names
    # neither the artefact nor the row. A resumed run reads a file written hours or days
    # earlier, possibly by hand, so the boundary is the place to be strict.
    required = {f.name for f in dataclass_fields(ContractRow)}
    for r in keep:
        short = set(required) - set(r)
        if short:
            raise SystemExit(
                f"{out}: row {r.get('path', '?')} is missing {sorted(short)}. "
                f"This artefact cannot be resumed -- it was not written by this version "
                f"of run_corpus.py, or it has been edited."
            )
    done = {r["path"] for r in keep}
    return keep, [f for f in files if str(f) not in done], prior


def summarise(rows: list[dict]) -> dict:
    n = len(rows)
    stages = Counter(r["stage"] for r in rows)
    order = ["discovered", "parsed", "compiled", "planned", "patched", "verified"]
    # cumulative: reaching a later stage implies passing every earlier one
    funnel = {s: sum(stages[x] for x in order[order.index(s):]) for s in order}

    verified = [r for r in rows if r["accepted"] > 0]
    planned = [r for r in rows if r["rounds"] > 0]
    gas_wins = [r for r in verified if r["runtime_delta"] < 0]
    sec_wins = [r for r in verified if r["findings_after"] < r["findings_before"]]
    joint = [r for r in verified
             if r["runtime_delta"] < 0 and r["findings_after"] <= r["findings_before"]]

    return {
        "n": n,
        "funnel": funnel,
        "planned_share": len(planned) / n if n else 0.0,
        "verified_share": len(verified) / n if n else 0.0,
        "verified_of_planned": len(verified) / len(planned) if planned else 0.0,
        "gas_win_share": len(gas_wins) / n if n else 0.0,
        "security_win_share": len(sec_wins) / n if n else 0.0,
        "joint_share": len(joint) / n if n else 0.0,
        "total_runtime_saved": sum(r["runtime_delta"] for r in verified),
        "exploits_closed": sum(r["exploits_closed"] for r in rows),
        # Both are zero for the full system and are the point of an ablation run.
        # `.get` because artefacts written before ablation support exist and reading
        # them must not crash the table generator.
        "unsound_accepted": sum(r.get("unsound", 0) for r in rows),
        "unchecked_accepted": sum(r.get("unchecked", 0) for r in rows),
        "conflicts_ignored": sum(r.get("conflicts_ignored", 0) for r in rows),
        "spliced": sum(r.get("spliced", 0) for r in rows),
        "blacklisted": sum(r.get("blacklisted", 0) for r in rows),
        "on_trial": sum(r.get("on_trial", 0) for r in rows),
        "on_trial_floor": sum(r.get("on_trial_floor", 0) for r in rows),
        "blacklisted_patterns": dict(sum(
            (Counter(r.get("blacklisted_patterns") or {}) for r in rows), Counter())),
        "on_trial_patterns": dict(sum(
            (Counter(r.get("on_trial_patterns") or {}) for r in rows), Counter())),
        "findings_resolved": sum(len(r["resolved"]) for r in rows),
        "tiers": dict(Counter(t for r in rows for t in r["tiers"])),
        "rejections": dict(Counter(x for r in rows for x in r["reject_reasons"])),
        "errors": dict(Counter(r["error"].split(":")[0] for r in rows if r["error"])),
        "wall_clock_s": sum(r["seconds"] for r in rows),
        "notes": [f"{Path(r['path']).name}: {n}"
                  for r in rows for n in r.get("notes", [])],
        "prompt_tokens": sum(r.get("prompt_tokens", 0) for r in rows),
        "completion_tokens": sum(r.get("completion_tokens", 0) for r in rows),
        # None if any contract's cost is unknown: averaging the priced subset would
        # report part of a run as all of it.
        "usd_cost": (None if any(r.get("usd_cost") is None for r in rows)
                     else sum(r.get("usd_cost") or 0.0 for r in rows)),
    }


def preflight_graph() -> int:
    """Refuse to start against a graph that is not seeded, and say how to seed it.

    Checked once here rather than discovered inside a worker. `record_failure` opens with
    `MATCH (p:Pattern {id:$pid})`, so against an empty graph it raises per contract and
    every row records a `KeyError` -- an infrastructure fault written into 143 result
    rows as though each contract had caused it. The equivalent silence is worse: before
    that `MATCH` was checked, an unseeded graph made the whole contextual blacklist inert
    and the run looked perfect.

    Compares against `load_patterns()` rather than against zero, because a graph seeded
    from an older library is the case that produces a *partial* mismatch, which is the
    one that would otherwise survive a smoke test.
    """
    from solsmith.kg.patterns import load_patterns
    from solsmith.kg.store import GraphStore

    expected = {p.id for p in load_patterns()}
    store = GraphStore()
    try:
        with store.session() as s:
            present = {r["id"] for r in s.run("MATCH (p:Pattern) RETURN p.id AS id")}
            # The code layer is optional -- the blacklist and evidence layers work
            # without it -- so this reports rather than refuses. It has to report,
            # though: two Neo4j instances on this machine both bind 7687, only one
            # carries the 211k-node code graph, and whichever is up decides whether
            # retrieval has exemplars to show. Against the pattern-only one the
            # pipeline runs perfectly and `function_context` simply returns nothing.
            code_nodes = s.run(
                "MATCH (n) WHERE n:Contract OR n:Function OR n:StateVar OR n:Modifier "
                "RETURN count(n) AS n").single()["n"]
    finally:
        store.close()
    if not code_nodes:
        print("  NOTE: this graph has no code layer, so retrieval will show no "
              "exemplars.\n"
              "  Two Neo4j instances contend for 7687 here and only one carries it; "
              "check\n"
              "  `python scripts/graph_report.py`. The run is still valid -- the "
              "blacklist and\n"
              "  evidence layers do not need it -- and the artefact records the count.",
              file=sys.stderr)
    missing = expected - present
    if missing:
        raise SystemExit(
            f"--graph: {len(missing)} of {len(expected)} patterns are not in the graph "
            f"({', '.join(sorted(missing)[:3])}{'...' if len(missing) > 3 else ''}). "
            f"Run `python scripts/build_kg.py` first -- otherwise every FAILED_IN write "
            f"fails and the feedback loop this flag exists to enable is off."
        )
    return int(code_nodes)


def main() -> int:
    # Frozen before the sweep starts: `stamp()` runs at the write, hours later, and
    # reads the tree from disk -- so an edit mid-run would record a digest for code
    # that never produced this artefact. See provenance.freeze_pipeline_digest.
    freeze_pipeline_digest()
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", type=Path, required=True)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--patcher", choices=["llm", "deterministic", "raw_llm", "self_refine"], default="deterministic")
    ap.add_argument("--ablation", default="full",
                    help="RQ4 arm; see solsmith/eval/ablation.py")
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--graph", action="store_true",
                    help="attach Neo4j, so FAILED_IN feedback and graph evidence are "
                         "live (see --jobs: feedback is order-dependent)")
    ap.add_argument("--out", type=Path, default=Path("rq1.json"))
    ap.add_argument("--resume", action="store_true",
                    help="keep the results already in --out and run only the contracts "
                         "missing from it; quota casualties are always re-run")
    ap.add_argument("--resume-across-pipelines", action="store_true",
                    help="allow --resume when the artefact was measured by different "
                         "code; the artefact records that it spans two pipeline states")
    args = ap.parse_args()

    files = sorted(args.corpus.rglob("*.sol"))
    if args.limit:
        files = files[:args.limit]
    if not files:
        print(f"no .sol files under {args.corpus}", file=sys.stderr)
        return 1

    # Fail here rather than after an hour of Foundry: an unknown arm would otherwise
    # fall through to the full system and produce a duplicate column labelled as an
    # ablation, which is worse than no result.
    get_ablation(args.ablation)
    code_layer_nodes = None
    if args.graph:
        code_layer_nodes = preflight_graph()
    rows: list[dict] = []
    resumed_from: dict | None = None
    spans_states = False
    if args.resume:
        rows, files, prior = resumable(args.out, files)
        # Sticky, and OR-ed rather than recomputed. The flag used to be derived fresh on
        # every resume as "prior digest != this tree", which is right the first time and
        # wrong afterwards: the second resume reads a prior the first one rewrote, finds
        # the digests equal, and sets it back to False -- erasing the record that earlier
        # rows came from somewhere else. Observed on the real LLM arm, which finished
        # claiming all 143 rows came from one version of the code when 130 did not.
        spans_states = bool(prior) and (
            prior.get("pipeline_digest") != pipeline_digest()
            or bool(prior.get("spans_pipeline_states"))
        )
        crossing_now = bool(prior) and prior.get("pipeline_digest") != pipeline_digest()
        if crossing_now and not args.resume_across_pipelines:
            print(f"refusing to resume {args.out}: it was measured by different code\n"
                  f"  artefact pipeline_digest {prior.get('pipeline_digest')}\n"
                  f"  this tree               {pipeline_digest()}\n\n"
                  f"Merging rows from two pipeline states into one artefact is exactly "
                  f"what that\nfield exists to prevent -- the resulting column would "
                  f"average two systems and say so\nnowhere.\n\n"
                  f"An arm needing more than one day of quota cannot avoid this forever: "
                  f"any edit to\nthe package or this runner, down to a print statement, "
                  f"changes the digest. So there\nis an override, "
                  f"--resume-across-pipelines, and it is not a way to silence the "
                  f"check:\nthe merged artefact records both digests and "
                  f"`spans_pipeline_states`, so a reader can\nsee the arm was assembled "
                  f"across two states and diff them. Use it once you have\nlooked at "
                  f"that diff; re-run the arm when you have not.",
                  file=sys.stderr)
            return 2
        if crossing_now:
            print(f"  resuming ACROSS pipeline states: "
                  f"{prior.get('pipeline_digest')} -> {pipeline_digest()}; "
                  f"recorded in the artefact.", file=sys.stderr)
        # The same refusal for settings. The digest covers code, and an LLM arm resumed
        # after the model in .env was changed -- or the temperature, or the fuzz seed --
        # would splice two configurations into one column with nothing to show it: the
        # artefact records one `config`, written at the end.
        changed = config_drift((prior or {}).get("config"), effective_config())
        if changed and not args.resume_across_pipelines:
            print(f"refusing to resume {args.out}: it was measured with different "
                  f"settings\n" + "\n".join(f"  {k}: {a!r} -> {b!r}"
                                            for k, (a, b) in changed.items())
                  + "\n\nRestore them, or re-run the arm. --resume-across-pipelines "
                  "overrides this too, and records that the artefact spans states.",
                  file=sys.stderr)
            return 2
        if changed:
            spans_states = True
            print(f"  resuming ACROSS settings: {sorted(changed)}; recorded in the "
                  f"artefact.", file=sys.stderr)
        resumed_from = prior
        if not files:
            print(f"{args.out} already covers every contract; nothing to resume")
            return 0
        if rows:
            print(f"resuming {args.out}: {len(rows)} contract(s) kept, "
                  f"{len(files)} to run")

    def make_run() -> dict:
        """The provenance block, evaluated fresh at every write.

        `stamp()` records `finished_utc`, so building this once up front would stamp every
        checkpoint -- and the final artefact -- with the moment the run *started*.
        """
        return stamp("run_corpus.py", corpus=str(args.corpus), patcher=args.patcher,
            ablation=args.ablation, jobs=args.jobs, limit=args.limit,
            timeout=args.timeout,
            # Recorded whenever a graph was attached, so "was code-layer RAG
            # live for this run?" is answerable from the artefact instead of
            # from whoever remembers which database was up that day.
            **({"code_layer_nodes": code_layer_nodes}
               if args.graph else {}),
            **({"resumed_from": {
                "git_commit": resumed_from.get("git_commit"),
                "finished_utc": resumed_from.get("finished_utc"),
                "pipeline_digest": resumed_from.get("pipeline_digest"),
                # Every state that contributed rows, in order. `resumed_from`
                # alone holds only the immediately preceding artefact, so a
                # second resume collapses the pair to "x -> x" and the note it
                # feeds announces a span while showing none.
                "pipeline_digest_chain": [
                    *(((resumed_from.get("resumed_from") or {})
                       .get("pipeline_digest_chain"))
                      or [resumed_from.get("pipeline_digest")]),
                    pipeline_digest(),
                ] if spans_states else None,
            },
                # True only when an operator passed the override, and then it is
                # the first thing a reader needs to know about this file.
                "spans_pipeline_states": spans_states}
               if resumed_from else {}))
    total = len(rows) + len(files)
    # The toolchain, checked once before any worker starts. Without this a missing
    # `forge` is discovered by every worker separately and the artefact records 143
    # identical error rows that read as a corpus property rather than a machine one.
    # After the argument and resume refusals on purpose: those need no toolchain, and
    # checking them first keeps them reachable -- and testable -- on a machine without
    # Foundry.
    from solsmith.doctor import require_toolchain
    try:
        require_toolchain()
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"running {len(files)} contracts, {args.jobs} jobs, "
          f"patcher={args.patcher}, ablation={args.ablation}\n")
    aborted = False
    t0 = time.time()
    with worker_pool(args.jobs) as pool:
        futures = {pool.submit(run_one, str(f), args.patcher, args.timeout,
                               args.ablation, args.graph): f
                   for f in files}
        for i, fut in enumerate(as_completed(futures), 1):
            row = fut.result()
            rows.append(row)
            mark = ("verified" if row["accepted"] else
                    "planned" if row["rounds"] else row["stage"])
            extra = ""
            if row["accepted"]:
                extra = f" {row['runtime_delta']:+d} gas"
                if row["exploits_closed"]:
                    extra += f", {row['exploits_closed']} exploit(s) closed"
            # Counted over the whole corpus, not over this process's share of it: on a
            # resumed run `[3/15]` beside a 143-contract arm reads as catastrophic loss.
            print(f"  [{len(rows):>3}/{total}] {mark:<10} "
                  f"{Path(row['path']).name[:44]:<44}{extra}")

            # Checkpoint after every contract. The alternative is what this used to do:
            # write once at the end, and lose the whole run to any interruption.
            write_artefact(args.out, make_run(), summarise(rows), rows, in_progress=True)

            if quota_exhausted(rows):
                # Abort rather than grind through the remaining contracts producing the
                # same error. Every one of them would fail identically, and the result
                # would be a complete file of zeros that reads as a failed method.
                aborted = True
                print(f"\n  {'!' * 60}")
                print("  ABORTED: the LLM daily quota is exhausted. The remaining "
                      f"{total - len(rows)} contracts")
                print("  would all fail the same way. These results are NOT a "
                      "measurement of the")
                print("  pipeline -- they are a record of an experiment that could not "
                      "run.")
                print()
                print("  Re-run with --resume tomorrow to finish them. What is already "
                      "measured is")
                print("  kept; only the missing contracts and today's quota casualties "
                      "are run again.")
                print(f"  {'!' * 60}")
                for f in futures:
                    f.cancel()
                break

    m = summarise(rows)
    m["aborted_quota"] = aborted
    print(f"\n{'stage':<14} {'count':>6}  {'share':>7}")
    print("-" * 32)
    for stage, count in m["funnel"].items():
        print(f"{stage:<14} {count:>6}  {count / m['n']:>6.1%}")

    print(f"\nverified / planned      {m['verified_of_planned']:.1%}")
    print(f"gas improved            {m['gas_win_share']:.1%}")
    print(f"security improved       {m['security_win_share']:.1%}")
    print(f"joint (gas & no regr.)  {m['joint_share']:.1%}")
    print(f"total runtime gas saved {m['total_runtime_saved']:+d}")
    print(f"exploits demonstrably closed {m['exploits_closed']}")
    if m["unsound_accepted"]:
        print(f"UNSOUND acceptances     {m['unsound_accepted']}  "
              f"(accepted here, refuted by the full oracle)")
    if m["unchecked_accepted"]:
        print(f"unchecked acceptances   {m['unchecked_accepted']}  "
              f"(accepted here, oracle could not decide -- not a refutation)")
    if m["conflicts_ignored"]:
        print(f"antagonistic plans      {m['conflicts_ignored']}  "
              f"(CONFLICTS_WITH pair selected)")
    print(f"findings resolved       {m['findings_resolved']}")
    if m["tiers"]:
        print(f"verification tiers      {m['tiers']}")
    if m["rejections"]:
        print("\nrejections by cause")
        for cause, c in sorted(m["rejections"].items(), key=lambda t: -t[1]):
            print(f"  {cause:<16} {c}")
    if m["prompt_tokens"] or m["completion_tokens"]:
        usd = "unpriced" if m["usd_cost"] is None else f"${m['usd_cost']:.4f}"
        print(f"tokens                  {m['prompt_tokens']:,} prompt + "
              f"{m['completion_tokens']:,} completion, {usd}")
    if m["notes"]:
        # Loud, because each one is a number this run could not determine. Silence here
        # is the only thing that should read as "everything was measured".
        print(f"\n{len(m['notes'])} contract(s) reported a measurement that could not "
              f"be taken:")
        for n in m["notes"][:10]:
            print(f"  {n}")
    if m["errors"]:
        print("\nerrors by type")
        for err, c in sorted(m["errors"].items(), key=lambda t: -t[1]):
            print(f"  {err:<28} {c}")

    by_label: dict[str, list[dict]] = {}
    for r in rows:
        if r["label"]:
            by_label.setdefault(r["label"], []).append(r)
    if len(by_label) > 1:
        print(f"\n{'class':<28} {'n':>4} {'planned':>8} {'verified':>9}")
        print("-" * 52)
        for label, rs in sorted(by_label.items()):
            pl = sum(1 for r in rs if r["rounds"])
            ve = sum(1 for r in rs if r["accepted"])
            print(f"{label:<28} {len(rs):>4} {pl / len(rs):>7.0%} {ve / len(rs):>8.0%}")

    write_artefact(args.out, make_run(), m, rows, in_progress=False)
    print(f"\n{time.time() - t0:.0f}s wall clock, wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
