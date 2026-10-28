#!/usr/bin/env python3
"""Stage 2: run the dual loop over one project or a benchmark directory.

    python scripts/run_pipeline.py --project ./bench/vault --contract Vault
    python scripts/run_pipeline.py --bench ./bench --alpha 0.5 --beta 0.5
    python scripts/run_pipeline.py --bench ./bench --pareto        # sweep alpha

The loop is per *function*: retrieval, planning and the equivalence mode are all
function-scoped, while gas and Slither deltas are measured over the whole project. So
`run_one` walks the contract's functions, runs the loop on each, and accumulates one
`ContractResult`. Accepted patches are written back to the working copy, which means a
later function sees the earlier one's rewrite -- the antagonism between gas and security
patches is only observable if the passes actually compose on one artifact.

Nothing here mutates the project you point it at; everything happens in a copy.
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

from solsmith.agents.graph import build_dual_loop
from solsmith.agents.patcher import DeterministicPatcher, PatcherAgent
from solsmith.config import CONFIG
from solsmith.eval.cost import usd_cost
from solsmith.eval.metrics import ContractResult, aggregate
from solsmith.kg.facts import extract_facts
from solsmith.kg.patterns import load_patterns, load_preconditions
from solsmith.measure.gas import measure_delta
from solsmith.retrieval.planner import PatchPlanner
from solsmith.retrieval.retriever import ConstrainedRetriever
from solsmith.verify import harness_gen
from solsmith.verify.equivalence import (
    ComparisonPolicy,
    EquivalenceVerifier,
    symbolic_eligible,
)
from solsmith.verify.forge import ForgeRunner
from solsmith.verify.slither_delta import run_slither, security_delta

SEVERITY_HIGH_MED = {"High", "Medium"}


# ---------------------------------------------------------------------------- facts
def build_facts(project: Path, contract: str, solc: str | None = None):
    """FunctionFacts for every function of `contract`, from the Slither IR.

    Formerly a build-out stub. The work it described is done and lives in
    `solsmith/kg/facts.py`, which the CLI has been driving all along; this is the wiring
    that was missing, not the extraction.
    """
    result = extract_facts(contract_path(project, contract), solc)
    facts = result.for_contract(contract)
    if not facts:
        raise RuntimeError(f"no functions extracted for {contract}")
    return result, facts


def contract_path(project: Path, contract: str) -> Path:
    for candidate in (project / "src" / f"{contract}.sol", project / f"{contract}.sol"):
        if candidate.exists():
            return candidate
    hits = [p for p in project.rglob(f"{contract}.sol") if "lib/" not in str(p)]
    if not hits:
        raise RuntimeError(f"cannot locate {contract}.sol under {project}")
    return hits[0]


# -------------------------------------------------------------------------- harness
def build_harness(project: Path, contract: str, plan, original_source: str,
                  patched_source: str, findings: list[dict], solc: str | None = None):
    """Synthesise the differential harness for this contract's ABI.

    Entrypoint enumeration and attacker selection live in `verify/harness_gen.py`; this
    resolves the Slither contract object the enumeration needs and drops the result into
    the project's `test/` tree so `forge test --match-path` can find it.
    """
    from slither import Slither

    sl = Slither(str(contract_path(project, contract)), **({"solc": solc} if solc else {}))
    target = next((c for c in sl.contracts if c.name == contract), None)

    return harness_gen.synthesise(
        out_dir=project / "test" / "solsmith",
        contract=contract,
        mode=plan.equivalence_mode,
        original_source=original_source,
        patched_source=patched_source,
        slither_contract=target,
        findings=findings,
    )


# ------------------------------------------------------------------------------ run
def run_one(project: Path, contract: str, solc: str | None, alpha: float, beta: float,
            patcher_kind: str = "llm", store=None, verbose: bool = False) -> ContractResult:
    t0 = time.time()
    res = ContractResult(name=contract)

    work_root = Path(tempfile.mkdtemp(prefix="solsmith-"))
    work = work_root / project.name
    shutil.copytree(project, work, symlinks=True)

    try:
        forge = ForgeRunner(
            work, contract_source=contract_path(work, contract).relative_to(work))
        patcher = DeterministicPatcher() if patcher_kind == "deterministic" else PatcherAgent()
        retriever = ConstrainedRetriever(store, load_patterns(), load_preconditions())
        planner = PatchPlanner(alpha=alpha, beta=beta)
        verifier_impl = EquivalenceVerifier(work)

        src_path = contract_path(work, contract)
        baseline_findings = run_slither(src_path, solc)
        baseline_forge = forge.measure(contract)

        res.compiled = baseline_forge.compiled
        res.tests_passed = not baseline_forge.failures
        res.deploy_gas_before = baseline_forge.deploy_gas
        res.findings_before = len(baseline_findings)
        res.high_med_before = sum(f.get("impact") in SEVERITY_HIGH_MED
                                  for f in baseline_findings)
        if not baseline_forge.compiled:
            raise RuntimeError(f"baseline does not compile: {baseline_forge.compile_errors[:1]}")

        extraction, fn_facts = build_facts(work, contract, solc)
        latest_forge = baseline_forge
        accepted_any = False

        for key, facts in fn_facts.items():
            retrieval = retriever.retrieve(facts)
            plan = planner.plan(retrieval)
            if not plan.patches:
                continue
            if verbose:
                print(f"  {key}: plan={plan.pattern_ids} mode={plan.equivalence_mode.value}")

            source_before = src_path.read_text()
            targeted = [f.get("check") for f in baseline_findings
                        if any(facts.signature.split("(")[0] in str(e.get("name", ""))
                               for e in f.get("elements", []))]
            res.targeted_detectors.extend(t for t in targeted if t)

            def slither_delta_fn(s, _before=baseline_findings):
                return security_delta(_before, run_slither(src_path, solc))

            def verifier(s, _facts=facts, _before=source_before, _targeted=targeted):
                # The harness is torn down after every check. It defines a second and
                # third contract of the same name, so leaving it in place makes the next
                # round's `forge inspect` ambiguous and any harness that fails to compile
                # would be misread as the *patch* failing to compile.
                harness_dir = work / "test" / "solsmith"
                shutil.rmtree(harness_dir, ignore_errors=True)
                try:
                    harness = build_harness(
                        work, contract, s["plan"], _before, s["candidate_source"],
                        [f for f in baseline_findings if f.get("check") in _targeted], solc)
                    return verifier_impl.verify(
                        mode=s["plan"].equivalence_mode,
                        harness_path=harness.relative_to(work),
                        policy=ComparisonPolicy.for_plan(s["plan"].pattern_ids),
                        symbolic_eligible=symbolic_eligible(_facts),
                        target=(_facts.signature.split(".")[-1].split("(")[0]
                                if "(" in _facts.signature else None),
                    )
                finally:
                    shutil.rmtree(harness_dir, ignore_errors=True)

            def persist(s):
                src_path.write_text(s["candidate_source"])

            def measure_fn(s, _base=latest_forge):
                # `s["forge_after"]` is already the post-patch measurement taken by the
                # inner loop; re-running it here would double the cost of every round.
                return measure_delta(_base, s["forge_after"])

            app = build_dual_loop(
                retriever=retriever, planner=planner, patcher=patcher, forge=forge,
                verifier=verifier, store=store, slither_delta_fn=slither_delta_fn,
                measure_fn=measure_fn, persist=persist)

            final = app.invoke({
                "project_root": str(work), "contract": contract,
                "source": source_before, "solc": extraction.solc_version,
                "facts": facts, "round": 0, "history": [],
            })

            res.rounds += final.get("round", 0)
            res.tokens += final.get("tokens", 0)
            res.prompt_tokens += final.get("prompt_tokens", 0)
            res.completion_tokens += final.get("completion_tokens", 0)
            res.stop_reason = str(final.get("stop_reason"))

            if verbose:
                for rec in final.get("history", []):
                    verdict = rec.rejected.value if rec.rejected else "ACCEPTED"
                    print(f"      round {rec.index}: {verdict}"
                          + (f" | {rec.gas_summary}" if rec.gas_summary else "")
                          + (f" | {rec.equivalence_summary}" if rec.equivalence_summary else ""))
                if final.get("reject_detail"):
                    print(f"      detail: {str(final['reject_detail'])[:300]}")

            accepted = final.get("best_source")
            if accepted and not final.get("reject"):
                src_path.write_text(accepted)
                latest_forge = forge.measure(contract)
                if final.get("equivalence"):
                    eq = final["equivalence"]
                    # `ContractResult` carries one equivalence mode but a contract can
                    # accept both kinds of round. CONDITIONAL wins the label because it
                    # is the strictly stronger obligation -- it subsumes benign
                    # equivalence and adds the existential half -- so reporting a
                    # mixed contract as STRICT would drop the repair from CEPR
                    # entirely. Verification is conjunctive: every accepted round must
                    # have held, so one unverified round makes the contract unverified.
                    if not accepted_any or eq.mode.value == "CONDITIONAL":
                        res.equivalence_mode = eq.mode.value
                    res.equivalence_verified = (eq.verified if not accepted_any
                                                else res.equivalence_verified and eq.verified)
                    if eq.adversarial_divergent is not None:
                        res.adversarial_divergent = eq.adversarial_divergent
                    res.equivalence_tier = (eq.strongest_conclusive.value
                                            if eq.strongest_conclusive else None)
                    accepted_any = True
            else:
                src_path.write_text(source_before)
                forge.build()

        final_findings = run_slither(src_path, solc)
        res.findings_after = len(final_findings)
        res.high_med_after = sum(f.get("impact") in SEVERITY_HIGH_MED
                                 for f in final_findings)
        delta = security_delta(baseline_findings, final_findings)
        res.targeted_resolved = [f.get("check") for f in delta.resolved if f.get("check")]
        res.deploy_gas_after = latest_forge.deploy_gas

        gas = measure_delta(baseline_forge, latest_forge)
        res.runtime_gas_before = sum(baseline_forge.gas_per_function.values()) or None
        res.runtime_gas_after = (res.runtime_gas_before + gas.total_delta
                                 if res.runtime_gas_before else None)
    finally:
        shutil.rmtree(work_root, ignore_errors=True)
        res.wall_clock_s = time.time() - t0
        # Was never set, so `Metrics.mean_usd` averaged a field nobody wrote and every
        # Pareto row reported $0.00 per contract. The deterministic arm really is free
        # (it spends no tokens); an unpriced model yields None, which propagates through
        # `aggregate` as an unknown rather than as a zero.
        res.usd_cost = usd_cost(
            "" if patcher_kind == "deterministic" else CONFIG.llm.model,
            res.prompt_tokens, res.completion_tokens)
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", type=Path)
    ap.add_argument("--bench", type=Path)
    ap.add_argument("--contract", default=None)
    ap.add_argument("--solc", default=None)
    ap.add_argument("--alpha", type=float, default=0.5, help="weight on gas saving")
    ap.add_argument("--beta", type=float, default=0.5, help="weight on security gain")
    ap.add_argument("--pareto", action="store_true", help="sweep alpha 0->1")
    ap.add_argument("--attribution", choices=["joint", "loo"], default="joint")
    ap.add_argument("--patcher", choices=["llm", "deterministic"], default="llm",
                    help="'deterministic' exercises the loop without an API key")
    ap.add_argument("--neo4j", action="store_true", help="score with the graph's evidence")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--out", type=Path, default=Path("results.json"))
    args = ap.parse_args()
    # Pin the provenance to the code as it is now; `stamp` runs at the end.
    from solsmith.eval.provenance import freeze_pipeline_digest
    freeze_pipeline_digest()

    if not args.project and not args.bench:
        ap.error("one of --project or --bench is required")

    projects = ([(args.project, args.contract or args.project.name.title())] if args.project
                else [(p, p.name.title()) for p in sorted(args.bench.iterdir()) if p.is_dir()])

    store = None
    if args.neo4j:
        from solsmith.kg.store import GraphStore
        store = GraphStore()

    sweeps = ([(a / 10, 1 - a / 10) for a in range(11)] if args.pareto
              else [(args.alpha, args.beta)])
    all_rows = []
    try:
        for alpha, beta in sweeps:
            results = []
            for p, c in projects:
                if args.verbose:
                    print(f"[alpha={alpha:.1f}] {p} :: {c}")
                results.append(run_one(p, c, args.solc, alpha, beta,
                                       args.patcher, store, args.verbose))
            row = {"alpha": alpha, "beta": beta, **aggregate(results).as_row()}
            all_rows.append(row)
            print(json.dumps(row, indent=2))
    finally:
        if store:
            store.close()

    # Stamped like every other artefact. This was the one writer that emitted a bare
    # list, so `rq5-pareto.json` carried no pipeline digest and the staleness check
    # could not say whether the RQ5 table described the code in the tree -- it was
    # simply not asked.
    from solsmith.eval.provenance import stamp

    payload = {"run": stamp("run_pipeline.py", bench=str(args.bench or args.project),
                            pareto=args.pareto, patcher=args.patcher,
                            attribution=args.attribution, neo4j=args.neo4j,
                            alpha=None if args.pareto else args.alpha,
                            beta=None if args.pareto else args.beta),
               "rows": all_rows}
    args.out.write_text(json.dumps(payload, indent=2))
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
