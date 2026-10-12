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

The sequential picks are taken the way `run_baseline.py` takes them: the best-scoring
candidate within each family, with safety edges off, since the source systems have none.
This over-approximates slightly -- the second pass of a real sequential run sees the code
the first pass wrote -- so a count here is an upper bound on where the arms can differ.
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.kg.corpus import solc_for_pragma
from solsmith.kg.facts import extract_facts
from solsmith.kg.patterns import load_patterns, load_preconditions
from solsmith.kg.priors import PriorSet
from solsmith.kg.schema import PatternFamily
from solsmith.paths import ESS_PRIORS
from solsmith.retrieval.planner import PatchPlanner
from solsmith.retrieval.retriever import ConstrainedRetriever


def _best(cands, family):
    pool = [c for c in cands if c.pattern.family is family]
    return max(pool, key=lambda c: c.score) if pool else None


def analyse(path: Path, contract: str, retrievers, planner) -> dict:
    binpath = solc_for_pragma(path.read_text())
    solc = str(binpath) if binpath else None
    facts_by_fn = extract_facts(str(path), solc).for_contract(contract)

    fns = []
    for key, facts in facts_by_fn.items():
        free = retrievers[False].retrieve(facts, top_k=16)
        guarded = retrievers[True].retrieve(facts, top_k=16)
        gas, vuln = (_best(free.candidates, PatternFamily.GAS),
                     _best(free.candidates, PatternFamily.VULN))
        row = {"function": key, "gas": gas and gas.pattern.id,
               "vuln": vuln and vuln.pattern.id, "conflict": False,
               "safety": False, "joint": [], "differs": False}
        if gas and vuln:
            row["conflict"] = (vuln.pattern.id in gas.pattern.conflicts_with
                               or gas.pattern.id in vuln.pattern.conflicts_with)
        if gas:
            reason = guarded.excluded.get(gas.pattern.id, "")
            row["safety"] = "endanger" in reason
        row["joint"] = planner.plan(guarded).pattern_ids if guarded.candidates else []
        sequential = {p for p in (row["gas"], row["vuln"]) if p}
        row["differs"] = bool(sequential) and set(row["joint"]) != sequential
        fns.append(row)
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

    targets = {Path(r["path"]).resolve(): r.get("contract")
               for r in json.loads(args.targets.read_text())["rows"]}
    rows, skipped = [], []
    files = sorted(args.corpus.rglob("*.sol"))
    for i, f in enumerate(files, 1):
        try:
            contract = targets.get(f.resolve())
            if not contract:
                raise LookupError(f"no target recorded in {args.targets}")
            rows.append(analyse(f, contract, retrievers, planner))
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
    pairs = collections.Counter((fn["gas"], fn["vuln"]) for fn in both if fn["conflict"])
    tally["conflicting_pairs"] = [{"gas": g, "vuln": v, "n": n}
                                  for (g, v), n in pairs.most_common()]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"tally": tally, "rows": rows, "skipped": skipped},
                                   indent=1))
    print(json.dumps(tally, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
