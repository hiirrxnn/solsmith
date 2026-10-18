#!/usr/bin/env python3
"""RQ4: run the corpus once per component ablation and report what each one costs.

    python scripts/run_ablation.py --corpus corpus/smartbugs/reentrancy
    python scripts/run_ablation.py --corpus corpus/smartbugs --arms full,no_planner
    python scripts/run_ablation.py --corpus corpus/smartbugs --out-dir rq4/

Seven components are claimed as contributions. `eval/metrics.ABLATIONS` named them and
nothing ran them, so "is the planner necessary?" had no answer -- and a component whose
removal is never tried is a design decision, not a finding.

Each arm disables exactly one mechanism (`solsmith/eval/ablation.py`) and holds the
corpus, the pattern library, the patcher and the compiler fixed. Use `--patcher
deterministic` for a result that reproduces exactly; the LLM arm's run-to-run variance is
40% on verified counts (docs/EXPERIMENTS.md), which is wider than most of the differences
this table is trying to resolve.

## Reading the table

Four arms weaken what gets *proposed*. Their `verified` column compares directly with the
full system's, because acceptance is untouched: a repair verified under `no_planner` is
verified in exactly the sense it is under `full`.

Two arms weaken what gets *accepted*, and their `verified` column does not compare with
anything. `no_outer_loop` accepts every patch that compiles, passes the author's tests
and satisfies Slither -- so of course it accepts more, and reporting that as a better
funnel is precisely the error the whole project exists to refuse. What it reports instead
is **unsound**: patches it accepted that the full oracle refutes. That column is the
correctness guarantee prior work actually offers, priced.

`no_feedback` needs `--graph --passes 2`, and the runner now refuses to run it without
them rather than printing a zero. A `FAILED_IN` edge written while running contract 40 can
only change retrieval on contract 41 onwards, and only if a graph is attached, so a
one-pass no-graph run measures nothing -- and a zero there reads as "self-improvement
contributes nothing", which is a claim about the mechanism rather than about the run.

    python scripts/run_ablation.py --corpus corpus/smartbugs/reentrancy \
        --arms full,no_feedback --graph --passes 2 --out-dir rq4-feedback

Both arms take the same number of passes even though `no_feedback` writes no `FAILED_IN`
edges, because `feed_evidence` writes `Instance`/`EVIDENCE_FOR` in *every* arm: pass one
moves the ESS evidence that pass two plans against, so a one-pass `no_feedback` against a
two-pass `full` would differ in evidence as well as in feedback and the difference would
be charged to feedback. `wipe_learned` clears both between arms for the same reason.

A null result here is a result. The deterministic patcher has five rules, so there is a
real chance the penalty never changes which pattern is selected -- and reporting that,
with the mechanism demonstrably live, is worth more than the N/A this arm carried while
no graph could be attached at all.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from concurrent.futures import as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from run_corpus import quota_exhausted, run_one, summarise

from solsmith.eval.ablation import ABLATIONS
from solsmith.eval.ablation import get as get_ablation
from solsmith.eval.provenance import freeze_pipeline_digest, stamp
from solsmith.workers import worker_pool

# Rendering is not part of this script's digest; see ablation_report's docstring.
from ablation_report import (  # noqa: E402,F401
    comparable,
    delta,
    effort_over,
    funnel_over,
    identical_to,
    refutation_split,
    report,
)

DEFAULT_ARMS = ["full", "no_code_rag", "no_constraints", "no_safety_edges",
                "no_planner", "no_outer_loop", "no_symbolic"]


def wipe_learned() -> tuple[int, int]:
    """Reset everything an arm *learns*, keeping everything an arm is *given*.

    Arms have to be independent, and two different residues break that.

    `FAILED_IN` is the obvious one: `full` writes those edges as it goes, so a
    `no_feedback` arm run afterwards starts against a graph already carrying the previous
    arm's failures -- and `failure_penalty` reads them whatever the arm says, because the
    read is gated on the store existing rather than on `ab.feedback`.

    `Instance`/`EVIDENCE_FOR` is the one that is easy to miss, and I did miss it first
    time. `feed_evidence` fires on `eq.verdict == "upheld"` in **every** arm, not only in
    arms with feedback enabled, so a completed arm leaves measured gas deltas behind that
    the next arm's `empirical_saving_score` reads and plans against. Clearing FAILED_IN
    alone would have left the second arm scoring patterns off the first arm's results and
    charged the difference to whichever mechanism was being ablated.

    Patterns, preconditions, properties and the code layer stay: those are the fixed
    input to every arm, and re-seeding them between arms would be the same mistake
    pointing the other way.
    """
    from solsmith.kg.store import GraphStore

    store = GraphStore()
    try:
        with store.session() as s:
            edges = s.run("MATCH ()-[f:FAILED_IN]->() RETURN count(f) AS n").single()["n"]
            inst = s.run("MATCH (i:Instance) RETURN count(i) AS n").single()["n"]
            s.run("MATCH ()-[f:FAILED_IN]->() DELETE f")
            s.run("MATCH (i:Instance) DETACH DELETE i")
        return edges, inst
    finally:
        store.close()


def set_blacklist_threshold(n: int) -> None:
    """Set the contextual blacklist threshold for this sweep and every worker it spawns.

    A flag rather than the environment variable the feedback arms were first run under:
    that setting reached no artefact, so the registered command for those arms -- which
    set nothing -- ran at threshold 0 and produced a table with no exclusions in it.
    Exported as well as set, because workers are spawned processes that build their own
    `CONFIG` from the environment; setting only this process's copy would stamp a
    threshold the measurement never used.
    """
    import os

    from solsmith.config import CONFIG

    os.environ["SOLSMITH_FAILURE_BLACKLIST_N"] = str(n)
    object.__setattr__(CONFIG.loop, "failure_blacklist_n", n)


def set_failure_key(scheme: str) -> None:
    """Set the context-key scheme for this sweep and every worker it spawns; see
    `set_blacklist_threshold` for why both the environment and CONFIG are set."""
    import os

    from solsmith.config import CONFIG

    os.environ["SOLSMITH_FAILURE_KEY"] = scheme
    object.__setattr__(CONFIG.loop, "failure_key", scheme)


def snapshot_learned() -> dict:
    """Everything `wipe_learned` deletes, so the sweep can put it back when it ends.

    `wipe_learned` is right *between* arms and was wrong *after* the last one: it left
    the production graph holding whatever the final arm happened to write. The graph is
    not scratch space. Its `Instance` evidence is what `graph_tour.py` shows as "evidence
    the graph has learned from its own runs", what `sync_priors.py` mirrors into
    `.ess-priors.json`, and what every `--graph` run's ESS reads. One feedback sweep
    would have replaced 21 accumulated measurements with one arm's residue, and the next
    demo would have shown that residue as the system's learning -- with no record that
    anything had happened.
    """
    from solsmith.kg.store import GraphStore

    store = GraphStore()
    try:
        with store.session() as s:
            instances = [dict(r) for r in s.run(
                """MATCH (i:Instance)-[e:EVIDENCE_FOR]->(p:Pattern)
                   RETURN properties(i) AS i, properties(e) AS e, p.id AS p""")]
            failed = [dict(r) for r in s.run(
                """MATCH (p:Pattern)-[f:FAILED_IN]->(c:Precondition)
                   RETURN p.id AS p, c.id AS c, properties(f) AS f""")]
        return {"instances": instances, "failed_in": failed}
    finally:
        store.close()


def restore_learned(snap: dict) -> tuple[int, int]:
    """Put back exactly what `snapshot_learned` saw, replacing whatever the arms left."""
    from solsmith.kg.store import GraphStore

    wipe_learned()
    store = GraphStore()
    try:
        with store.session() as s:
            for row in snap["instances"]:
                s.run("""MATCH (p:Pattern {id:$p})
                         CREATE (i:Instance) SET i = $i
                         CREATE (i)-[e:EVIDENCE_FOR]->(p) SET e = $e""",
                      p=row["p"], i=row["i"], e=row["e"])
            for row in snap["failed_in"]:
                s.run("""MATCH (p:Pattern {id:$p})
                         MERGE (c:Precondition {id:$c})
                         CREATE (p)-[f:FAILED_IN]->(c) SET f = $f""",
                      p=row["p"], c=row["c"], f=row["f"])
            got = s.run("MATCH (i:Instance) RETURN count(i) AS n").single()["n"]
    finally:
        store.close()
    if got != len(snap["instances"]):
        # Loud: a restore that silently lost evidence is the defect this exists to fix.
        raise RuntimeError(f"restored {got} Instance node(s), expected "
                           f"{len(snap['instances'])}; the snapshot is intact in memory "
                           f"only -- re-run build_kg.py and sync_priors.py")
    return len(snap["instances"]), len(snap["failed_in"])


def run_arm(files: list[Path], arm: str, patcher: str, jobs: int,
            timeout: float, graph: bool = False) -> dict:
    """One arm over one corpus.

    `graph` attaches Neo4j. It is what makes `no_feedback` measurable at all: `FAILED_IN`
    edges are written by one contract and read by the next, so without a graph the arm
    and the full system are the same program and the honest report is N/A.

    The ordering it depends on is also why `jobs` is forced to 1 here. With four workers,
    which contract sees which edge is a race, so two runs of the same arm need not agree
    -- and an ablation whose result is not reproducible measures nothing. Every other arm
    is contract-independent and parallelises safely, which is why this is not the default.
    """
    if graph and jobs != 1:
        print(f"  [{arm}] --graph forces --jobs 1: feedback is order-dependent")
        jobs = 1
    rows: list[dict] = []
    aborted = False
    with worker_pool(jobs) as pool:
        futures = [pool.submit(run_one, str(f), patcher, timeout, arm, graph)
                   for f in files]
        for i, fut in enumerate(as_completed(futures), 1):
            row = fut.result()
            rows.append(row)
            mark = ("verified" if row["accepted"] else
                    "planned" if row["rounds"] else row["stage"])
            flag = ""
            if row.get("unsound"):
                flag = f"  UNSOUND x{row['unsound']}"
            elif row.get("conflicts_ignored"):
                flag = f"  conflict x{row['conflicts_ignored']}"
            print(f"  [{arm:<16} {i:>3}/{len(files)}] {mark:<10} "
                  f"{Path(row['path']).name[:38]:<38}{flag}")
            # `run_corpus` aborts on a spent daily quota and this loop did not, although
            # it reuses that module's worker. With `--patcher llm` the difference is the
            # whole result: every remaining contract fails identically, the arm completes,
            # and the artefact is a full table of zeros -- which reads as the mechanism
            # contributing nothing rather than as an arm that never ran. An ablation is
            # the worst place for that, because the zero is the finding.
            if quota_exhausted(rows):
                aborted = True
                print(f"  [{arm}] ABORTED: the LLM daily quota is exhausted after "
                      f"{len(rows)} of {len(files)} contracts. The rest would fail "
                      f"identically; this arm is not a measurement.")
                for f in futures:
                    f.cancel()
                break
    m = summarise(rows)
    m["ablation"] = arm
    m["aborted_quota"] = aborted
    return {"summary": m, "rows": rows, "aborted_quota": aborted}


def load_arm(out_dir: Path, arm: str) -> dict | None:
    path = out_dir / f"rq4-{arm}.json"
    return json.loads(path.read_text()) if path.exists() else None


def main() -> int:
    # Before anything runs: `stamp()` fires hours later, at each arm's write, and reads
    # the tree from disk. Freezing here is what makes the recorded digest describe the
    # code that actually produced the arm.
    freeze_pipeline_digest()
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", type=Path, required=True)
    ap.add_argument("--reuse", action="store_true",
                    help="skip arms whose JSON is already in --out-dir, and rebuild the "
                         "table from what is there. Re-run one arm by deleting its file; "
                         "a sweep is hours long and an arm should not have to be "
                         "repeated because a later one changed")
    ap.add_argument("--arms", default=",".join(DEFAULT_ARMS),
                    help=f"comma-separated; known: {','.join(ABLATIONS)}")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--patcher", choices=["llm", "deterministic", "raw_llm", "self_refine"],
                    default="deterministic")
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--blacklist-n", type=int, default=None,
                    help="consecutive failures before the contextual blacklist excludes a "
                         "pattern (0 = off, the default). The feedback arms in docs/ were "
                         "measured at 3")
    ap.add_argument("--failure-key", choices=["first_active", "requires"], default=None,
                    help="which precondition a FAILED_IN edge is keyed on; see "
                         "kg.store.failure_context. Recorded in each arm's config")
    ap.add_argument("--passes", type=int, default=1,
                    help="passes over the corpus per arm; the last one is measured and "
                         "the earlier ones warm the graph. Only meaningful with --graph")
    ap.add_argument("--graph", action="store_true",
                    help="attach Neo4j so the FAILED_IN feedback loop is live; forces "
                         "--jobs 1 because the mechanism is order-dependent")
    ap.add_argument("--out-dir", type=Path, default=Path("rq4"))
    args = ap.parse_args()
    if args.blacklist_n is not None:
        set_blacklist_threshold(args.blacklist_n)
    if args.failure_key is not None:
        set_failure_key(args.failure_key)

    arms = [a.strip() for a in args.arms.split(",") if a.strip()]
    for a in arms:
        get_ablation(a)          # fail on a typo now, not after an hour of Foundry

    files = sorted(args.corpus.rglob("*.sol"))
    if args.limit:
        files = files[:args.limit]
    if not files:
        print(f"no .sol files under {args.corpus}", file=sys.stderr)
        return 1

    if args.passes > 1 and not args.graph:
        print("--passes only means something with --graph: with no graph attached there "
              "is nothing for one pass to leave behind for the next, so the extra passes "
              "would repeat identical work and the last would be reported as though it "
              "had learned from them.", file=sys.stderr)
        return 2

    if "no_feedback" in arms and not args.graph:
        # Printing a zero here would read as "self-improvement contributes nothing",
        # which is a claim about the mechanism rather than about the run. Without a
        # graph, `full` and `no_feedback` are the same program.
        print("no_feedback needs --graph: FAILED_IN edges are written by one contract "
              "and read by the next, so with no graph attached this arm and the full "
              "system execute identically. Start Neo4j and re-run with --graph.",
              file=sys.stderr)
        return 2

    args.out_dir.mkdir(parents=True, exist_ok=True)
    print(f"{len(files)} contracts x {len(arms)} arms, patcher={args.patcher}\n")

    results: dict[str, dict] = {}
    t0 = time.time()
    snap = snapshot_learned() if args.graph else None
    lock = None
    if args.graph:
        # Keeps the demo server off the graph while this sweep is measuring it.
        import os

        from solsmith.paths import GRAPH_EXPERIMENT_LOCK
        lock = GRAPH_EXPERIMENT_LOCK
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(f"{os.getpid()} run_ablation --out-dir {args.out_dir}")
    try:
        _run_arms(args, arms, files, results)
    finally:
        if snap is not None:
            n_inst, n_fail = restore_learned(snap)
            print(f"  restored the graph's learned state: {n_inst} Instance(s), "
                  f"{n_fail} FAILED_IN edge(s)")
        if lock is not None:
            lock.unlink(missing_ok=True)
    text = report(results, args.patcher)
    print(text)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "rq4-table.md").write_text(text)
    print(f"{time.time() - t0:.0f}s wall clock, wrote {args.out_dir}/rq4-table.md")
    return 0


def _run_arms(args, arms: list[str], files: list[Path], results: dict[str, dict]) -> None:
    for arm in arms:
        if args.reuse:
            cached = load_arm(args.out_dir, arm)
            if cached is not None:
                results[arm] = cached
                print(f"  [{arm:<16}] reusing {args.out_dir}/rq4-{arm}.json\n")
                continue
        if args.graph:
            edges, inst = wipe_learned()
            print(f"  [{arm:<16}] cleared {edges} FAILED_IN edge(s) and {inst} "
                  f"Instance(s) left by the last arm")
        # Warm-up passes. A FAILED_IN edge written on contract 40 can only change
        # retrieval from contract 41 onwards, so the first pass over a corpus measures
        # the mechanism barely at all -- the graph starts empty and fills as it goes.
        # The measured pass is the last one, run against a graph the earlier passes
        # populated. Both arms take the same number of passes even though `no_feedback`
        # writes no FAILED_IN edges, because `feed_evidence` writes Instance evidence in
        # *every* arm: a one-pass `no_feedback` against a two-pass `full` would differ in
        # ESS evidence as well as in feedback, and the difference would be charged to
        # feedback.
        for warm in range(1, args.passes):
            print(f"  [{arm:<16}] warm-up pass {warm}/{args.passes - 1}")
            run_arm(files, arm, args.patcher, args.jobs, args.timeout, args.graph)
        res = run_arm(files, arm, args.patcher, args.jobs, args.timeout,
                      args.graph)
        results[arm] = res
        # Recreated before every write, not once at startup. A sweep is hours long and
        # the directory can go away underneath it -- ours did, and an arm that had just
        # finished 31 contracts died on `FileNotFoundError` at the write, taking the six
        # completed arms in the same directory with it.
        args.out_dir.mkdir(parents=True, exist_ok=True)
        path = args.out_dir / f"rq4-{arm}.json"
        # `graph` and `passes` decide whether an arm was *capable* of measuring what it
        # ablates, so the report has to read them rather than assume. Without them the
        # `no_feedback` row said "not measured" whether or not a graph had been attached.
        res["run"] = stamp("run_ablation.py", corpus=str(args.corpus), arm=arm,
                           patcher=args.patcher, jobs=args.jobs, limit=args.limit,
                           timeout=args.timeout, graph=args.graph, passes=args.passes)
        path.write_text(json.dumps(res, indent=2, default=str))
        print(f"  -> {path}\n")


if __name__ == "__main__":
    raise SystemExit(main())
