#!/usr/bin/env python3
"""RQ2 at benchmark scale, before running it: how often does the corpus offer a conflict?

    .venv/bin/python scripts/rq2_opportunity.py corpus/smartbugs --out workdir/rq2-opportunity.json

Joint planning can only beat sequential composition on a function where both families
propose something *and* the two choices interact: a CONFLICTS_WITH edge between the
sequential picks, or a gas pick that a MAY_VIOLATE edge would refuse because the function
currently holds the property it endangers. Everywhere else the two strategies apply the
same rewrites and an end-to-end comparison measures nothing but noise. The case studies
(`bench/staking`, `bench/vault`) were built to contain such a function; whether the
benchmark contains any is a fact about the benchmark, and checkable statically -- facts and
retrieval only, no compiler runs beyond Slither's, no forge.

A sequential pass plans within its own family, with safety edges off, since the systems
it reproduces have none -- in-family reasoning kept, everything across families dropped,
as in `run_rq2_corpus.py`. This over-approximates slightly -- the second pass of a real
sequential run sees the code the first pass wrote -- so a count here is an upper bound on
where the arms can differ.
"""
from __future__ import annotations

import argparse
import collections
import json
import shutil
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.kg.facts import extract_facts
from solsmith.kg.patterns import load_patterns, load_preconditions
from solsmith.kg.priors import PriorSet
from solsmith.kg.schema import PatternFamily
from solsmith.paths import ESS_PRIORS
from solsmith.retrieval.planner import PatchPlanner
from solsmith.retrieval.retriever import ConstrainedRetriever
from solsmith.scaffold import make_project


def _family_plan(planner, retrieval, family) -> list[str]:
    """What a pass confined to one family plans: in-family reasoning, nothing across."""
    pool = [c for c in retrieval.candidates if c.pattern.family is family]
    return planner.plan(replace(retrieval, candidates=pool)).pattern_ids if pool else []


def analyse(path: Path, contract: str, retrievers, planner, by_id) -> dict:
    # Facts are read inside a scaffolded project with the compiler left to it, exactly as
    # the pipeline reads them. Handing Slither a compiler binary instead misreports the
    # version on 0.4.x files (`solc_lt_0_8_0` unmet), which silently drops the overflow
    # guard from every candidate list -- the first version of this script did that.
    work = Path(tempfile.mkdtemp(prefix="solsmith-rq2o-"))
    try:
        make_project(work / "p", path.read_text(), path.name)
        facts_by_fn = extract_facts(str(work / "p" / "src" / path.name),
                                    None).for_contract(contract)
    finally:
        shutil.rmtree(work, ignore_errors=True)

    fns = []
    for key, facts in facts_by_fn.items():
        free = retrievers[False].retrieve(facts, top_k=16)
        guarded = retrievers[True].retrieve(facts, top_k=16)
        gas = _family_plan(planner, free, PatternFamily.GAS)
        vuln = _family_plan(planner, free, PatternFamily.VULN)
        joint = planner.plan(guarded).pattern_ids if guarded.candidates else []
        conflict = any(v in by_id[g].conflicts_with or g in by_id[v].conflicts_with
                       for g in gas for v in vuln)
        safety = any("endanger" in guarded.excluded.get(g, "") for g in gas)
        sequential = set(gas) | set(vuln)
        fns.append({"function": key, "gas": gas, "vuln": vuln, "joint": joint,
                    "conflict": conflict, "safety": safety,
                    "differs": bool(sequential) and set(joint) != sequential})
    return {"path": str(path), "contract": contract, "functions": fns}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("corpus", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    # The subject of each file is the one the pipeline chose (`select_target`, which
    # needs findings from a scaffolded project); read it from a corpus artefact rather
    # than re-deriving it, so the two analyses are about the same contracts.
    ap.add_argument("--targets", type=Path, default=Path("rq1-smartbugs-deterministic.json"))
    args = ap.parse_args()

    patterns, preconds = load_patterns(), load_preconditions()
    priors = PriorSet.load(ESS_PRIORS)
    retrievers = {s: ConstrainedRetriever(None, patterns, preconds, priors=priors,
                                          safety_edges=s) for s in (True, False)}
    planner = PatchPlanner(alpha=0.5, beta=0.5)
    by_id = {p.id: p for p in patterns}

    targets = {Path(r["path"]).resolve(): r.get("contract")
               for r in json.loads(args.targets.read_text())["rows"]}
    rows, skipped = [], []
    files = sorted(args.corpus.rglob("*.sol"))
    for i, f in enumerate(files, 1):
        try:
            contract = targets.get(f.resolve())
            if not contract:
                raise LookupError(f"no target recorded in {args.targets}")
            rows.append(analyse(f, contract, retrievers, planner, by_id))
        except Exception as exc:                              # noqa: BLE001
            # A datum, not a silence: the pipeline loses the same files at `parsed`.
            skipped.append({"path": str(f), "error": f"{type(exc).__name__}: {exc}"[:200]})
        if i % 20 == 0:
            print(f"  {i}/{len(files)}", flush=True)

    fns = [fn for r in rows for fn in r["functions"]]
    both = [fn for fn in fns if fn["gas"] and fn["vuln"]]
    tally = {
        "contracts": len(rows), "skipped": len(skipped), "functions": len(fns),
        "gas_only": sum(bool(fn["gas"]) and not fn["vuln"] for fn in fns),
        "vuln_only": sum(bool(fn["vuln"]) and not fn["gas"] for fn in fns),
        "both_families": len(both),
        "conflict_between_picks": sum(fn["conflict"] for fn in both),
        "gas_pick_endangers_held_property": sum(fn["safety"] for fn in fns),
        "joint_differs_from_sequential": sum(fn["differs"] for fn in fns),
        "contracts_where_joint_differs": sum(any(fn["differs"] for fn in r["functions"])
                                             for r in rows),
    }
    pairs = collections.Counter(
        (g, v) for fn in both if fn["conflict"] for g in fn["gas"] for v in fn["vuln"]
        if v in by_id[g].conflicts_with or g in by_id[v].conflicts_with)
    tally["conflicting_pairs"] = [{"gas": g, "vuln": v, "n": n}
                                  for (g, v), n in pairs.most_common()]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"tally": tally, "rows": rows, "skipped": skipped},
                                   indent=1))
    print(json.dumps(tally, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
