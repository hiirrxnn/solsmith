#!/usr/bin/env python3
"""What the patch prompt's exemplars show the model, measured without the model.

    python scripts/eval_exemplars.py replay      # ~2 min: plans every SmartBugs round
    python scripts/eval_exemplars.py score       # ~3 min: three retrievals per round

`eval_retrieval.py` asks whether the k-NN finds a function's clones. That is not the
question a repair prompt depends on. A round is planned against one function, with a
pattern that must *establish* a property and a target whose other properties must be
*kept*, and three exemplars are pasted into the prompt beside it. What matters is what
those three demonstrate. So this replays the planning half of every SmartBugs round --
the same calls `optimise()` makes, with no Foundry and no LLM -- and scores the
exemplars three ways:

    thesis   the query and ranking the thesis measured: the regex slice of the function,
             the whole file when the slice misses, nothing excluded, similarity and trust
    exact    Slither's span of the function as the query, its own clone group excluded
             (the `no_exemplar_properties` arm on branch `next`)
    aware    exact, then ranked by what each exemplar holds against what the round wants
    shape    aware, with exemplars that call out (or not) as the target does first
             within each tier (`full` on `next`)

The independent check: `aware` and `shape` rank by the sidecar (Slither's detectors), so
counting what they promote by the same yardstick is partly circular. For reentrancy
repairs the table also counts exemplars with the checks-effects-interactions *shape* by
the ingest's own CFG flags -- an external call, no state written after it -- which no
ranking variant reads.

Nothing here runs a patcher, so it measures what the model is *shown*, not what it then
does. Only an LLM arm measures the second, and the rule library reads no exemplars.

The planning replay uses the SmartBugs files as `run_corpus.py` does, scaffolded into a
Foundry project so forge picks each file's compiler; first-pass rounds only (follow-up
rounds after a rejection reuse their function's query).
"""
from __future__ import annotations

import argparse
import json
import shutil
import statistics
import sys
import tempfile
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / "workdir" / "exemplars"
MARKER = "<yes> <report>"          # SmartBugs' ground-truth annotation


# ------------------------------------------------------------------ replay

def replay_file(path_str: str, scratch: str) -> list[dict]:
    """Every first-pass round `optimise()` would plan for one file. Runs in a worker."""
    import logging
    import warnings

    logging.disable(logging.CRITICAL)
    warnings.filterwarnings("ignore")
    from slither import Slither

    from solsmith.eval.ablation import FULL
    from solsmith.kg.facts import extract_facts
    from solsmith.kg.patterns import load_patterns, load_preconditions
    from solsmith.kg.priors import PriorSet
    from solsmith.optimise import (
        _contract_name,
        _declared_source,
        _function_source,
        select_target,
    )
    from solsmith.paths import ESS_PRIORS
    from solsmith.retrieval.planner import PatchPlanner
    from solsmith.retrieval.retriever import ConstrainedRetriever
    from solsmith.scaffold import make_project
    from solsmith.verify.slither_delta import run_slither

    path = Path(path_str)
    rel = str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else path_str
    original = path.read_text()
    stem = _contract_name(original, path.stem)
    tmp = Path(tempfile.mkdtemp(prefix="replay-", dir=scratch))
    try:
        work = make_project(tmp / "project", original, f"{stem}.sol")
        src = work / "src" / f"{stem}.sol"
        findings = run_slither(src, None)
        analysis = Slither(str(src))
        contract = select_target(analysis, stem, findings)
        extraction = extract_facts(str(src), None)
    except Exception as exc:                                    # noqa: BLE001
        return [{"file": rel, "error": f"{type(exc).__name__}: {exc}"[:300]}]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    patterns = load_patterns()
    retriever = ConstrainedRetriever(None, patterns, load_preconditions(),
                                     priors=PriorSet.load(ESS_PRIORS),
                                     safety_edges=FULL.safety_edges,
                                     constraints=FULL.constraints)
    planner = PatchPlanner(alpha=0.5, beta=0.5, conflict_aware=FULL.planner)
    fn_facts = extraction.for_contract(contract)
    rounds = [(key, facts, retriever.retrieve(facts)) for key, facts in fn_facts.items()]
    if fn_facts:
        whole = retriever.retrieve_contract(fn_facts)
        if whole.facts is not None:
            rounds.append((f"{contract} <contract scope>", whole.facts, whole))
    out = []
    for key, facts, retrieval in rounds:
        plan = planner.plan(retrieval)
        if not plan.patches:
            continue
        out.append({
            "file": rel, "contract": contract, "key": key,
            "signature": facts.signature,
            "patterns": list(plan.pattern_ids),
            "establishes": sorted({e for sp in plan.patches
                                   for e in sp.pattern.establishes}),
            "holds": sorted(facts.holds_properties),
            "calls_out": facts.n_external_calls > 0,
            "slice": _function_source(original, key),
            "exact": _declared_source(analysis, key),
        })
    return out


def cmd_replay(args) -> int:
    corpus = ROOT / "corpus" / "smartbugs"
    files = sorted(str(p) for p in corpus.rglob("*.sol"))
    args.out.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix="eval-exemplars-"))
    target = args.out / "rounds.jsonl"
    n_rounds = n_err = 0
    try:
        with target.open("w") as fh, ProcessPoolExecutor(args.workers) as pool:
            futs = [pool.submit(replay_file, f, str(scratch)) for f in files]
            for done, fut in enumerate(as_completed(futs), 1):
                for row in fut.result():
                    fh.write(json.dumps(row) + "\n")
                    n_err += "error" in row
                    n_rounds += "error" not in row
                if done % 25 == 0 or done == len(files):
                    print(f"  {done}/{len(files)} files", flush=True)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    print(f"{n_rounds} planned rounds, {n_err} files not analysable -> {target}")
    return 0


# ------------------------------------------------------------------ score

VARIANTS = ("thesis", "exact", "aware", "shape")
# The properties a reentrancy repair adds; for these the independent check applies.
REENTRANCY = {"reentrancy_safe", "cei_compliant"}


def _queries(r: dict, original: str) -> dict[str, tuple[str, list[str], set[str], bool | None]]:
    """(query text, clone groups to exclude, wanted properties, calls_out) per variant."""
    from solsmith.kg.corpus import clone_id

    thesis_q = r["slice"] or original
    exact = r["exact"] or r["slice"]
    exact_q = exact or original
    excl = [clone_id(exact)] if exact else []
    wanted = set(r["holds"]) | set(r["establishes"])
    return {"thesis": (thesis_q, [], set(), None),
            "exact": (exact_q, excl, set(), None),
            "aware": (exact_q, excl, wanted, None),
            "shape": (exact_q, excl, wanted, r["calls_out"])}


def score(index, rounds: list[dict]) -> dict:
    """Per-variant tallies over every round, plus per-class repair tallies."""
    import numpy as np

    from solsmith.kg.corpus import clone_id
    from solsmith.retrieval.rag import HOLDS, LACKS

    by_key = {(d.file, d.contract, d.signature): d for d in index.docs}
    row_of = {d.id: i for i, d in enumerate(index.docs)}
    sources: dict[str, str] = {}
    t: dict[str, Counter] = {v: Counter() for v in VARIANTS}
    dist: dict[str, list[float]] = {v: [] for v in VARIANTS}
    per_class: dict[str, dict[str, Counter]] = defaultdict(
        lambda: {v: Counter() for v in VARIANTS})
    for r in rounds:
        if r["file"] not in sources:
            sources[r["file"]] = (ROOT / r["file"]).read_text()
        original = sources[r["file"]]
        scope = "<contract scope>" in r["key"]
        contract, _, signature = r["key"].partition(".")
        target = None if scope else by_key.get((r["file"], contract, signature))
        exact = r["exact"] or r["slice"]
        own_clone = clone_id(exact) if exact else None
        wanted = set(r["holds"]) | set(r["establishes"])
        # A repair round: the plan adds a property the function does not have.
        repair = bool(set(r["establishes"]) - set(r["holds"]))
        klass = r["file"].split("/")[2]
        v_target = (index.encoder.encode([exact])[0] if exact else None)
        for variant, (query, excl, want, calls) in _queries(r, original).items():
            refs = index.search(query, r["signature"], exclude_clones=excl,
                                properties=want, calls_out=calls)
            c = t[variant]
            c["rounds"] += 1
            c["scope rounds"] += scope
            if scope:
                continue
            c["function rounds"] += 1
            c["whole-file query"] += query == original
            c["target in exemplars"] += any(target is not None and x.doc.id == target.id
                                            for x in refs)
            c["own clone group"] += any(own_clone and x.doc.clone == own_clone
                                        for x in refs)
            c["same file"] += any(x.doc.file == r["file"] for x in refs)
            c["exemplars"] += len(refs)
            c["carry SmartBugs labels"] += sum(MARKER in x.doc.source for x in refs)
            standings = [index.standing(x.doc.id, wanted) for x in refs]
            c["exemplar holds all wanted"] += sum(s == HOLDS for s in standings)
            c["exemplar unknown"] += sum(s not in (HOLDS, LACKS) for s in standings)
            c["exemplar lacks a wanted"] += sum(s == LACKS for s in standings)
            if v_target is not None:
                for x in refs:
                    dist[variant].append(float(np.linalg.norm(
                        index.vectors[row_of[x.doc.id]] - v_target)))
            if repair:
                # Holding a property can be vacuous -- a function that calls nothing
                # is reentrancy-safe -- so the strict count also asks that the
                # exemplar do what the target does: call out, when the target does.
                calls_out = r["calls_out"]
                strict = any(s == HOLDS and (x.doc.n_external_calls > 0 or not calls_out)
                             for s, x in zip(standings, refs))
                pc = per_class[klass][variant]
                for counter in (c, pc):
                    counter["repair rounds"] += 1
                    counter["repair: a demonstration shown"] += HOLDS in standings
                    counter["repair: ... that also calls out"] += strict
                    counter["repair: only the bug shown"] += bool(standings) and all(
                        s == LACKS for s in standings)
                if REENTRANCY & (set(r["establishes"]) - set(r["holds"])):
                    # Independent of the sidecar: the ingest's own CFG reading of the
                    # exemplar, which the ranking never consults. A call with no state
                    # written after it is the checks-effects-interactions shape.
                    c["reentrancy repairs"] += 1
                    c["... a CEI-shaped exemplar shown"] += any(
                        x.doc.n_external_calls > 0 and not x.doc.state_write_after_call
                        for x in refs)
                    # The conditional rate: `shape` promotes exemplars that call out,
                    # so of those, how many order the call safely. Nothing ranks on it.
                    calling = [x for x in refs if x.doc.n_external_calls > 0]
                    c["... exemplars that call out"] += len(calling)
                    c["... of which write nothing after"] += sum(
                        not x.doc.state_write_after_call for x in calling)
    return {"tallies": t, "distance": dist, "per_class": per_class}


def cmd_score(args) -> int:
    from solsmith.retrieval.rag import CodeIndex

    rounds_file = args.out / "rounds.jsonl"
    rows = [json.loads(line) for line in rounds_file.open() if line.strip()]
    rounds = [r for r in rows if "error" not in r]
    index = CodeIndex.load(args.index)
    if index.lacks is None:
        print(f"{args.index} has no properties sidecar; run "
              f"`scripts/kg_extend.py sidecar` first", file=sys.stderr)
        return 1
    res = score(index, rounds)
    t = res["tallies"]
    lines = [(f"{len(rounds)} rounds over {len({r['file'] for r in rounds})} SmartBugs "
              f"files ({len(rows) - len(rounds)} files not analysable)"), ""]
    head = f"  {'':<34}" + "".join(f"{v:>10}" for v in VARIANTS)
    lines.append(head)
    order = ["function rounds", "whole-file query", "target in exemplars",
             "own clone group", "same file", "exemplars", "exemplar holds all wanted",
             "exemplar unknown", "exemplar lacks a wanted", "carry SmartBugs labels",
             "repair rounds", "repair: a demonstration shown",
             "repair: ... that also calls out", "repair: only the bug shown",
             "reentrancy repairs", "... a CEI-shaped exemplar shown",
             "... exemplars that call out", "... of which write nothing after"]
    for k in order:
        lines.append(f"  {k:<34}" + "".join(f"{t[v][k]:>10,}" for v in VARIANTS))
    d = res["distance"]
    lines.append(f"  {'median distance to the function':<34}" + "".join(
        f"{statistics.median(d[v]):>10.3f}" if d[v] else f"{'-':>10}" for v in VARIANTS))
    lines += ["", "  repair rounds with a demonstration that also calls out, by class:",
              f"    {'':<28} {'n':>4}" + "".join(f"{v:>8}" for v in VARIANTS)]
    for klass, pc in sorted(res["per_class"].items()):
        n = pc["thesis"]["repair rounds"]
        lines.append(f"    {klass:<28} {n:>4}" + "".join(
            f"{pc[v]['repair: ... that also calls out']:>8}" for v in VARIANTS))
    text = "\n".join(lines)
    print(text)
    (args.out / "score.txt").write_text(text + "\n")
    (args.out / "score.json").write_text(json.dumps(
        {"tallies": {v: dict(c) for v, c in t.items()},
         "per_class": {k: {v: dict(c) for v, c in pc.items()}
                       for k, pc in res["per_class"].items()}}, indent=1))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=OUT)
    sub = ap.add_subparsers(dest="cmd", required=True)
    rp = sub.add_parser("replay", help="plan every SmartBugs round (Slither, no Foundry fuzz)")
    rp.add_argument("--workers", type=int, default=4)
    rp.set_defaults(func=cmd_replay)
    sc = sub.add_parser("score", help="score the exemplars three ways")
    sc.add_argument("--index", type=Path, default=ROOT / ".kgindex")
    sc.set_defaults(func=cmd_score)
    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
