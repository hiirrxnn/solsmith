#!/usr/bin/env python3
"""RQ2: is the joint formulation necessary, or does sequential composition suffice?

    python scripts/run_baseline.py --project bench/staking --contract Staking

`docs/EXPERIMENTS.md` calls this the decisive experiment: if running gas optimization
and security repair one after the other were lossless, the joint formulation would have
no subject. Three arms over the same contract and the same rewrites:

    joint          SolSmith. The planner reads CONFLICTS_WITH, sees that
                   gas.storage_to_memory_cache and vuln.cei_reorder are mutually
                   exclusive on this function, and drops one.

    gas_first      GasAgent-repro then SCPatcher-repro. Each pass ranks candidates
                   within its own family and applies the best. Neither pass can see the
                   other's edges, because in the source systems the other family does
                   not exist.

    vuln_first     The same pipeline in the other order, to show the loss is not an
                   artefact of which pass runs first.

Every arm uses the identical patcher and the identical pattern library. The *only*
difference is whether cross-family tension edges are consulted, which is what isolates
the contribution.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.agents.patcher import DeterministicPatcher, PatcherAgent
from solsmith.eval.provenance import stamp
from solsmith.kg.facts import extract_facts
from solsmith.kg.patterns import load_patterns, load_preconditions
from solsmith.kg.priors import PriorSet
from solsmith.kg.schema import PatternFamily
from solsmith.measure.gas import measure_delta
from solsmith.paths import ESS_PRIORS
from solsmith.retrieval.planner import PatchPlanner
from solsmith.retrieval.retriever import ConstrainedRetriever
from solsmith.verify.forge import ForgeRunner
from solsmith.verify.slither_delta import run_slither, security_delta

HIGH_MED = {"High", "Medium"}


class _Plan:
    """Minimal stand-in so a bare pattern list can drive `patcher.apply`."""

    def __init__(self, pattern_ids):
        self.pattern_ids = list(pattern_ids)
        self.patches = []
        self.objective = 0.0


def contract_path(project: Path, contract: str) -> Path:
    for c in (project / "src" / f"{contract}.sol", project / f"{contract}.sol"):
        if c.exists():
            return c
    hits = [p for p in project.rglob(f"{contract}.sol") if "lib/" not in str(p)]
    if not hits:
        raise RuntimeError(f"cannot locate {contract}.sol under {project}")
    return hits[0]


ARMS = {
    # arm            -> (family order, consult MAY_VIOLATE safety edges)
    "joint":              (None, True),
    "gas_first":          ((PatternFamily.GAS, PatternFamily.VULN), False),
    "vuln_first":         ((PatternFamily.VULN, PatternFamily.GAS), False),
    "gas_first_guarded":  ((PatternFamily.GAS, PatternFamily.VULN), True),
    "vuln_first_guarded": ((PatternFamily.VULN, PatternFamily.GAS), True),
}


def run_arm(arm: str, project: Path, contract: str, patcher, retrievers, planner,
            solc, verbose: bool) -> dict:
    """Apply one strategy end to end on a scratch copy. Returns a result row."""
    t0 = time.time()
    work_root = Path(tempfile.mkdtemp(prefix=f"solsmith-{arm}-"))
    work = work_root / project.name
    shutil.copytree(project, work, symlinks=True)
    applied: list[str] = []
    try:
        shutil.rmtree(work / "test" / "solsmith", ignore_errors=True)
        src = contract_path(work, contract)
        forge = ForgeRunner(work, contract_source=src.relative_to(work))
        baseline = forge.measure(contract)
        baseline_findings = run_slither(src, solc)

        # Which families run and in what order, and whether the retriever is allowed to
        # consult MAY_VIOLATE. The `_guarded` arms keep the safety edges but still skip
        # the planner, which separates the two mechanisms: safety exclusion refuses a
        # rewrite that would break a property the function *currently holds*, while
        # CONFLICTS_WITH refuses a pair that cannot coexist in one round regardless.
        families, safety = ARMS[arm]
        passes = [None] if families is None else list(families)
        retriever = retrievers[safety]

        for family in passes:
            extraction = extract_facts(str(src), solc)
            for key, facts in extraction.for_contract(contract).items():
                retrieval = retriever.retrieve(facts)
                if not retrieval.candidates:
                    continue

                if family is None:
                    plan = planner.plan(retrieval)
                    ids = plan.pattern_ids
                else:
                    # Rank within the family and take the best. No CONFLICTS_WITH, no
                    # MAY_VIOLATE across families -- the source systems have neither.
                    in_family = [c for c in retrieval.candidates
                                 if c.pattern.family is family]
                    ids = [max(in_family, key=lambda c: c.score).pattern.id] if in_family else []
                if not ids:
                    continue

                current = src.read_text()
                result = patcher.apply(_Plan(ids), facts, current, contract,
                                       facts.holds_properties)
                if result.source.strip() == current.strip():
                    continue
                src.write_text(result.source)
                applied.extend(result.applied or ids)
                if verbose:
                    tag = family.value if family else "JOINT"
                    print(f"    [{tag}] {key}: applied {result.applied or ids}")

        after = forge.measure(contract)
        after_findings = run_slither(src, solc)
        delta = measure_delta(baseline, after)
        sec = security_delta(baseline_findings, after_findings)

        return {
            "arm": arm,
            "applied": applied,
            "compiled": after.compiled,
            "tests_passed": after.tests_passed,
            "tests_total": after.tests_total,
            "tests_green": after.compiled and not after.failures,
            "failures": [f.get("test") for f in after.failures][:3],
            "runtime_delta": delta.runtime_delta,
            "deploy_delta": delta.deploy_delta,
            "high_med_before": sum(f.get("impact") in HIGH_MED for f in baseline_findings),
            "high_med_after": sum(f.get("impact") in HIGH_MED for f in after_findings),
            "resolved": [f.get("check") for f in sec.resolved],
            "introduced": [f.get("check") for f in sec.introduced],
            "wall_clock_s": round(time.time() - t0, 1),
        }
    finally:
        shutil.rmtree(work_root, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", type=Path, required=True)
    ap.add_argument("--contract", required=True)
    ap.add_argument("--solc", default=None)
    ap.add_argument("--patcher", choices=["llm", "deterministic"], default="deterministic")
    ap.add_argument("--priors", type=Path, default=ESS_PRIORS)
    ap.add_argument("--arms",
                    default="joint,gas_first,vuln_first,"
                            "gas_first_guarded,vuln_first_guarded")
    ap.add_argument("--out", type=Path, default=Path("rq2.json"))
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    # Pin the provenance to the code as it is now; `stamp` runs at the end.
    from solsmith.eval.provenance import freeze_pipeline_digest
    freeze_pipeline_digest()

    patcher = DeterministicPatcher() if args.patcher == "deterministic" else PatcherAgent()
    priors = PriorSet.load(args.priors)
    retrievers = {
        safety: ConstrainedRetriever(None, load_patterns(), load_preconditions(),
                                     priors=priors, safety_edges=safety)
        for safety in (True, False)
    }
    planner = PatchPlanner(alpha=0.5, beta=0.5)

    rows = []
    for arm in args.arms.split(","):
        print(f"── {arm}")
        row = run_arm(arm.strip(), args.project, args.contract, patcher, retrievers,
                      planner, args.solc, args.verbose)
        rows.append(row)

    print(f"\n{'arm':<20} {'tests':>9}  {'runtime':>8} {'high/med':>9}  applied")
    print("-" * 78)
    for r in rows:
        tests = f"{r['tests_passed']}/{r['tests_total']}"
        green = "ok " if r["tests_green"] else "BROKEN"
        rt = f"{r['runtime_delta']:+d}" if r["runtime_delta"] is not None else "n/a"
        sec = f"{r['high_med_before']}→{r['high_med_after']}"
        print(f"{r['arm']:<20} {tests:>6} {green:<6} {rt:>8} {sec:>9}  "
              f"{','.join(sorted(set(r['applied']))) or '-'}")
        if r["failures"]:
            print(f"{'':<20} failing: {', '.join(str(f) for f in r['failures'])}")

    args.out.write_text(json.dumps({
        "run": stamp("run_baseline.py", project=str(args.project),
                     contract=args.contract, patcher=args.patcher,
                     arms=list(ARMS)),
        "rows": rows,
    }, indent=2))
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
