#!/usr/bin/env python3
"""Regenerate every committed artefact the documents are built from, in one command.

    .venv/bin/python scripts/reproduce.py              # run until everything is current
    .venv/bin/python scripts/reproduce.py --plan       # say what is stale and what would run
    .venv/bin/python scripts/reproduce.py --no-llm     # deterministic steps only, no API key

Each step is an existing driver invoked exactly as `scripts/results_table.py`'s registry
says to rebuild its artefact; this script adds only the scheduling. It is meant to be
started and left: the full set is about a day of compute and three to four days of wall
clock, because the LLM steps need roughly 1,500 requests against a free tier that allows
500 a day.

Three decisions shape it, each because the obvious alternative corrupts a result:

* **One step at a time.** On this 8-core, 8 GB machine two sweeps at once push contracts
  across the per-contract limit, and `verified` is only stable away from that limit
  -- concurrency would change verdicts, not just durations.
* **LLM work first whenever quota is live.** Quota resets at Pacific midnight whether or
  not it was used, so an idle window is lost for good; deterministic steps have no clock
  and fill the gaps. A step that exhausts the quota stops, is resumed after the reset from
  its own checkpoint, and the scheduler moves to deterministic work meanwhile.
* **A step that needs a whole window starts at the top of one.** The LLM feedback sweep
  is ~500 requests, and an ablation arm cut short by quota is not a measurement -- its
  graph was warmed by a pass that will not be repeated identically. So it only starts
  when no LLM work has been done yet in the current Pacific day.

An artefact is current when its pipeline digest and its driver's digest both match this
tree and it is neither a checkpoint nor quota-aborted. A stale one is deleted before its
step runs -- it is in git -- so a resume can never splice two pipelines together.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from solsmith.eval.provenance import driver_digest, pipeline_digest

PY = sys.executable
PACIFIC = ZoneInfo("America/Los_Angeles")
STATE = ROOT / "workdir" / "reproduce" / "state.json"
LOGS = ROOT / "workdir" / "reproduce"


@dataclass
class Step:
    name: str
    argv: list[str]
    outputs: list[str]                       # paths or globs relative to ROOT
    llm: bool = False
    graph: bool = False
    whole_window: bool = False
    after: list[list[str]] = field(default_factory=list)   # commands run on success
    env: dict[str, str] = field(default_factory=dict)      # set for this step only

    def expected(self) -> list[Path]:
        """Every output path this step must leave behind (globs expanded by arm)."""
        return [ROOT / o for o in self.outputs]


# The per-contract wall-clock limit, in seconds, for every corpus and ablation step. One
# constant because it is one setting: the registry in results_table.py documents it, and a
# step at a different limit would measure a different corpus. Raised from 1800 for the
# campaign after Evaluation 3: `0x52d2e0f9` verifies in 1050-1360 s on a quiet machine and
# was lost to the 1800 s limit under campaign load twice, which is a timing loss reported
# as a funnel loss.
LIMIT = "2700"


def corpus(*args: str) -> list[str]:
    return [PY, "-u", "scripts/run_corpus.py", "--jobs", "4", "--timeout", LIMIT, *args]


def ablation(out_dir: str, arms: list[str], *args: str) -> tuple[list[str], list[str]]:
    argv = [PY, "-u", "scripts/run_ablation.py", "--timeout", LIMIT, "--reuse",
            "--arms", ",".join(arms), "--out-dir", out_dir, *args]
    return argv, [f"{out_dir}/rq4-{a}.json" for a in arms]


RQ4_ARMS = ["full", "no_code_rag", "no_constraints", "no_outer_loop", "no_planner",
            "no_safety_edges", "no_symbolic"]
REENTRANCY = "corpus/smartbugs/reentrancy"
# 0x2a is the seed every other artefact uses; the other four are arbitrary and fixed.
SENSITIVITY_SEEDS = ["0x2a", "0x1", "0x2", "0x3", "0x4"]
# Repeats of the full LLM arm on the reentrancy class, identical to rq4a-llm. At
# temperature 0 the provider still samples differently run to run, and the only
# measurement of how much was "two runs gave 5 and 7"; with rq4a/llm.json these make four.
LLM_REPEATS = [1, 2, 3]


def steps() -> list[Step]:
    fb_llm, fb_llm_out = ablation("rq4-feedback-llm", ["full", "no_feedback"], "--corpus",
                                  REENTRANCY, "--patcher", "llm", "--graph", "--passes",
                                  "2", "--blacklist-n", "3")
    fb_det, fb_det_out = ablation("rq4-feedback", ["full", "no_feedback"], "--corpus",
                                  REENTRANCY, "--graph", "--passes", "2", "--blacklist-n",
                                  "3")
    # The same sweep under the requirement-scoped key, so the two keying schemes are
    # compared on one pipeline rather than across revisions. Deterministic only: the
    # rule library prices a key's exclusions cheaply, and the LLM sweep above uses the
    # default key so it stays comparable with the previously measured LLM result.
    fb_req, fb_req_out = ablation("rq4-feedback-requires", ["full", "no_feedback"],
                                  "--corpus", REENTRANCY, "--graph", "--passes", "2",
                                  "--blacklist-n", "3", "--failure-key", "requires")
    rq4, rq4_out = ablation("rq4", RQ4_ARMS, "--corpus", REENTRANCY)
    unchecked, unchecked_out = ablation("rq4-unchecked", ["full", "no_outer_loop"],
                                        "--corpus",
                                        "corpus/smartbugs/unchecked_low_level_calls")
    return [
        # ---- LLM, in priority order: the headline comparison first
        Step("rq1-llm", corpus("--corpus", "corpus/smartbugs", "--patcher", "llm",
                               "--resume", "--out", "rq1-smartbugs-llm.json"),
             ["rq1-smartbugs-llm.json"], llm=True),
        Step("rq4-feedback-llm", fb_llm, fb_llm_out, llm=True, graph=True,
             whole_window=True),
        Step("rq4a-llm", corpus("--corpus", REENTRANCY, "--patcher", "llm", "--resume",
                                "--out", "rq4a/llm.json"), ["rq4a/llm.json"], llm=True),
        *[Step(f"llm-rep{k}", corpus("--corpus", REENTRANCY, "--patcher", "llm", "--resume",
                                     "--out", f"llm-variance/llm-rep{k}.json"),
               [f"llm-variance/llm-rep{k}.json"], llm=True)
          for k in LLM_REPEATS],
        Step("rq4a-raw_llm", corpus("--corpus", REENTRANCY, "--patcher", "raw_llm",
                                    "--resume", "--out", "rq4a/raw_llm.json"),
             ["rq4a/raw_llm.json"], llm=True),
        Step("rq4a-self_refine", corpus("--corpus", REENTRANCY, "--patcher", "self_refine",
                                        "--resume", "--out", "rq4a/self_refine.json"),
             ["rq4a/self_refine.json"], llm=True),
        # ---- deterministic
        Step("rq1-deterministic", corpus("--corpus", "corpus/smartbugs", "--patcher",
                                         "deterministic", "--out",
                                         "rq1-smartbugs-deterministic.json"),
             ["rq1-smartbugs-deterministic.json"]),
        Step("attackers", [PY, "-u", "scripts/validate_attackers.py", "--jobs", "4",
                           "--out", "attackers.json"], ["attackers.json"]),
        Step("rq2-staking", [PY, "-u", "scripts/run_baseline.py", "--project",
                             "bench/staking", "--contract", "Staking", "--out", "rq2.json"],
             ["rq2.json"]),
        Step("rq2-vault", [PY, "-u", "scripts/run_baseline.py", "--project", "bench/vault",
                           "--contract", "Vault", "--out", "rq2-vault.json"],
             ["rq2-vault.json"]),
        # RQ2 on the benchmark rather than the two case studies, judged by the oracle.
        Step("rq2-corpus", [PY, "-u", "scripts/run_rq2_corpus.py", "--jobs", "4",
                            "--out", "rq2-corpus.json"], ["rq2-corpus.json"]),
        Step("rq5", [PY, "-u", "scripts/run_pipeline.py", "--bench", "./bench", "--pareto",
                     "--patcher", "deterministic", "--out", "rq5-pareto.json"],
             ["rq5-pareto.json"],
             after=[[PY, "scripts/pareto_table.py", "--out", "rq5-table.md"]]),
        Step("rq4", rq4, rq4_out),
        Step("rq4-unchecked", unchecked, unchecked_out),
        Step("rq4-feedback", fb_det, fb_det_out, graph=True),
        Step("rq4-feedback-requires", fb_req, fb_req_out, graph=True),
        # ---- seed sensitivity: the fixed fuzz seed makes every result reproducible and
        # also makes it one sample; these measure how much a different sample moves it.
        *[Step(f"seed-{seed}", corpus("--corpus", REENTRANCY, "--patcher", "deterministic",
                                      "--out", f"seed-sensitivity/seed-{seed}.json"),
               [f"seed-sensitivity/seed-{seed}.json"], env={"SOLSMITH_FUZZ_SEED": seed})
          for seed in SENSITIVITY_SEEDS],
    ]


# ------------------------------------------------------------------ currency

def status(path: Path) -> str:
    """'current', 'missing', 'stale', 'resumable' (same code, unfinished) or 'aborted'."""
    if not path.exists():
        return "missing"
    try:
        payload = json.loads(path.read_text())
    except json.JSONDecodeError:
        return "stale"
    run = (payload.get("run") if isinstance(payload, dict) else None) or {}
    if run.get("pipeline_digest") != pipeline_digest():
        return "stale"
    script = run.get("script", "")
    if script and run.get("driver_digest") != driver_digest(script):
        return "stale"
    summary = payload.get("summary") or {}
    if payload.get("aborted_quota") or summary.get("aborted_quota"):
        return "aborted"
    if run.get("in_progress"):
        return "resumable"
    return "current"


def pending(step: Step) -> bool:
    return any(status(p) != "current" for p in step.expected())


def prepare(step: Step, log) -> None:
    """Delete what cannot be continued, keep what can.

    A stale file is always deleted: resuming from it would splice two pipelines. An
    aborted ablation arm is deleted too, because `--reuse` would load it as finished. A
    corpus checkpoint on this same code is kept -- that is what `--resume` is for.
    """
    ablation_step = "run_ablation.py" in " ".join(step.argv)
    for p in step.expected():
        st = status(p)
        if st == "stale" or (st in ("aborted", "resumable") and ablation_step):
            log(f"  removing {p.relative_to(ROOT)} ({st})")
            p.unlink()
        p.parent.mkdir(parents=True, exist_ok=True)


# ------------------------------------------------------------------ quota

def pacific_day() -> str:
    return datetime.now(PACIFIC).strftime("%Y-%m-%d")


def next_reset() -> datetime:
    now = datetime.now(PACIFIC)
    midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0,
                                                  microsecond=0)
    return midnight + timedelta(minutes=10)      # a margin for clock skew


def quota_live() -> bool:
    """One tiny request. A daily-cap refusal says to wait; anything else says try."""
    try:
        from openai import OpenAI

        from solsmith.config import CONFIG
        if not CONFIG.llm.api_key:
            return False
        OpenAI(base_url=CONFIG.llm.base_url, api_key=CONFIG.llm.api_key,
               max_retries=0, timeout=30).chat.completions.create(
            model=CONFIG.llm.model, max_tokens=1,
            messages=[{"role": "user", "content": "ok"}])
        return True
    except Exception as exc:                                         # noqa: BLE001
        text = str(exc)
        return not ("429" in text and ("PerDay" in text or "per day" in text.lower()))


def graph_up() -> bool:
    from solsmith.doctor import OK, _graph
    return _graph().status == OK


# ------------------------------------------------------------------ state

def load_state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(state: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, indent=2))


# ------------------------------------------------------------------ running

def run(step: Step, log) -> bool:
    prepare(step, log)
    LOGS.mkdir(parents=True, exist_ok=True)
    logfile = LOGS / f"{step.name}.log"
    log(f"  running  {' '.join(step.argv[1:])}")
    log(f"  log      {logfile.relative_to(ROOT)}")
    t0 = time.time()
    with logfile.open("a") as fh:
        fh.write(f"\n===== {datetime.now().astimezone().isoformat(timespec='seconds')} =====\n")
        fh.flush()
        rc = subprocess.run(step.argv, cwd=ROOT, stdout=fh, stderr=subprocess.STDOUT,
                            env={**os.environ, **step.env}, check=False).returncode
        for cmd in step.after if rc == 0 else []:
            rc = subprocess.run(cmd, cwd=ROOT, stdout=fh, stderr=subprocess.STDOUT,
                                check=False).returncode
    states = {str(p.relative_to(ROOT)): status(p) for p in step.expected()}
    log(f"  finished rc={rc} in {(time.time() - t0) / 60:.0f} min: {states}")
    return rc == 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--plan", action="store_true", help="report and exit")
    ap.add_argument("--no-llm", action="store_true", help="skip every LLM step")
    ap.add_argument("--only", default="", help="comma-separated step names")
    args = ap.parse_args()

    def log(msg: str) -> None:
        line = f"[{datetime.now().astimezone().strftime('%m-%d %H:%M')}] {msg}"
        print(line, flush=True)
        LOGS.mkdir(parents=True, exist_ok=True)
        with (LOGS / "campaign.log").open("a") as fh:
            fh.write(line + "\n")

    chosen = [s for s in steps() if not args.only or s.name in args.only.split(",")]
    if args.no_llm:
        chosen = [s for s in chosen if not s.llm]

    log(f"pipeline {pipeline_digest()}")
    for s in chosen:
        marks = ", ".join(f"{p.relative_to(ROOT)}={status(p)}" for p in s.expected())
        log(f"  {'PENDING' if pending(s) else 'current'}  {s.name:<18} {marks}")
    if args.plan:
        return 0

    from solsmith.doctor import require_toolchain
    require_toolchain()

    state = load_state()
    llm_blocked_until: datetime | None = None
    failures: dict[str, int] = {}
    while True:
        todo = [s for s in chosen if pending(s) and failures.get(s.name, 0) < 2]
        if not todo:
            break
        llm_todo = [s for s in todo if s.llm]
        det_todo = [s for s in todo if not s.llm]
        now = datetime.now(PACIFIC)
        if llm_blocked_until and now >= llm_blocked_until:
            llm_blocked_until = None

        pick: Step | None = None
        if llm_todo and llm_blocked_until is None:
            fresh = state.get("llm_day") != pacific_day()
            candidates = [s for s in llm_todo if fresh or not s.whole_window]
            if candidates and quota_live():
                pick = candidates[0]
            else:
                llm_blocked_until = next_reset()
                log(f"LLM work waits for the quota reset at "
                    f"{llm_blocked_until.strftime('%m-%d %H:%M %Z')}")
        if pick is None and det_todo:
            pick = det_todo[0]
        if pick is None:
            wake = llm_blocked_until or next_reset()
            log(f"nothing runnable until {wake.strftime('%m-%d %H:%M %Z')}; sleeping")
            time.sleep(max(60.0, (wake - datetime.now(PACIFIC)).total_seconds()))
            continue

        if pick.graph and not graph_up():
            log(f"SKIP {pick.name}: Neo4j is not reachable; start it and re-run")
            failures[pick.name] = 99
            continue
        log(f"STEP {pick.name}")
        if pick.llm:
            state["llm_day"] = pacific_day()
            save_state(state)
        ok = run(pick, log)
        if pick.llm:
            # Again at the end: a step that started before the Pacific reset and ran past
            # it has spent part of the *new* day's budget, so that day is no longer fresh
            # -- otherwise the ~500-request feedback sweep would start on what is left and
            # be cut off mid-arm.
            state["llm_day"] = pacific_day()
            save_state(state)
        after = {status(p) for p in pick.expected()}
        # Only an artefact that *says* the quota ran out is a quota stop. A checkpoint
        # left unfinished means the step was killed or crashed; treating that as quota
        # would idle every LLM step until the next Pacific midnight for no reason.
        if pick.llm and "aborted" in after:
            llm_blocked_until = next_reset()
            log(f"  quota spent; {pick.name} resumes after "
                f"{llm_blocked_until.strftime('%m-%d %H:%M %Z')}")
        elif not ok or after != {"current"}:
            failures[pick.name] = failures.get(pick.name, 0) + 1
            log(f"  {pick.name} did not finish cleanly (attempt {failures[pick.name]})")

    left = [s.name for s in chosen if pending(s)]
    if left:
        log(f"STOPPED with {len(left)} step(s) not current: {', '.join(left)}")
        return 1
    log("all artefacts current; regenerating documents")
    subprocess.run([PY, "scripts/results_table.py", "--write"], cwd=ROOT, check=False)
    if os.path.exists(ROOT / "rq4a" / "llm.json"):
        subprocess.run([PY, "scripts/rq4a_table.py", "--dir", "rq4a", "--out",
                        "rq4a/rq4a-table.md"], cwd=ROOT, check=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
