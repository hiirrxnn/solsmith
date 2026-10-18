#!/usr/bin/env python3
"""RQ2 at benchmark scale: joint planning against sequential composition, judged by the oracle.

    .venv/bin/python scripts/run_rq2_corpus.py --jobs 4 --out rq2-corpus.json

`run_baseline.py` answers RQ2 on two case studies, judged by their authors' tests. The
benchmark has no tests, so here the judge is the oracle the pipeline already uses -- and
it is used *only* as a judge. No arm has it in the loop: the joint arm is the planner
alone, as the sequential arms are their family-local passes alone, so the one difference
between arms is still whether cross-family edges are consulted. Putting the oracle in the
joint arm's loop would compare "with a verifier" against "without one", which is RQ3.

Every arm's final contract is checked against the original once per function it changed:
CONDITIONAL where a repair was applied (honest behaviour kept, ordinary callers served,
the exploit closed), STRICT where only gas rewrites were. The arm's contract is `broken`
if any check found honest behaviour changed or an ordinary caller refused.

The arms run only on a contract with an *opportunity*: a function where the sequential
plans contain a gas rewrite and a repair joined by CONFLICTS_WITH, or a gas rewrite that a
safety edge refuses there (`rq2_opportunity.py` counts the same thing, statically).
Everywhere else they apply the same rewrites and would only add identical rows; the
contract is still recorded, with its empty opportunity list, so the denominator is the
corpus. `--all` runs the arms everywhere.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from collections import Counter, defaultdict
from dataclasses import replace
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
# At module level, not under `__main__`: workers are spawned and re-import this module,
# and they need `run_baseline` as much as the parent does.
sys.path.insert(0, str(ROOT / "scripts"))

ARMS = ("joint", "gas_first", "vuln_first")
# Family order per arm; `None` is the joint planner's single pass.
ORDER = {"joint": None, "gas_first": ("gas", "vuln"), "vuln_first": ("vuln", "gas")}


class _PassBroke(Exception):
    """A pass left source the next pass could not analyse -- it does not compile."""

    def __init__(self, applied: dict, cause: Exception):
        super().__init__(f"{type(cause).__name__}: {cause}")
        self.applied = applied


def _apply_arm(arm: str, src: Path, contract: str, patcher, retrievers, planner) -> dict:
    """Run one strategy's passes on `src` in place: {function: patterns applied}.

    The joint arm plans over both families with safety edges. A sequential arm plans
    *within* one family at a time, with no safety edges, so the only thing it lacks is
    what crosses families -- CONFLICTS_WITH between a gas rewrite and a repair, and the
    MAY_VIOLATE edges that refuse a gas rewrite on a function holding a property.

    `run_baseline.py` takes the single best candidate per family, which on the case
    studies is the same thing. On the corpus it is not: two repairs tie, the tie goes to
    one the rule library cannot apply to that shape, and the arm does nothing -- a loss
    caused by tie-breaking, which would be credited to joint planning.
    """
    from run_baseline import _Plan
    from solsmith.kg.facts import extract_facts
    from solsmith.kg.schema import PatternFamily

    family = {"gas": PatternFamily.GAS, "vuln": PatternFamily.VULN}
    order = ORDER[arm]
    passes = [None] if order is None else [family[f] for f in order]
    retriever = retrievers[order is None]
    applied: dict[str, list[str]] = defaultdict(list)
    for fam in passes:
        try:
            facts_now = extract_facts(str(src), None).for_contract(contract)
        except Exception as exc:                                  # noqa: BLE001
            # Only reachable after a pass wrote something: the original was analysed
            # before any arm ran. Reported as the composite not compiling, with what
            # was applied -- it used to surface as an arm that changed nothing.
            if not applied:
                raise
            raise _PassBroke(dict(applied), exc) from exc
        for key, facts in facts_now.items():
            retrieval = retriever.retrieve(facts)
            if not retrieval.candidates:
                continue
            if fam is None:
                ids = planner.plan(retrieval).pattern_ids
            else:
                pool = [c for c in retrieval.candidates if c.pattern.family is fam]
                ids = (planner.plan(replace(retrieval, candidates=pool)).pattern_ids
                       if pool else [])
            if not ids:
                continue
            current = src.read_text()
            result = patcher.apply(_Plan(ids), facts, current, contract,
                                   facts.holds_properties)
            if result.source.strip() == current.strip():
                continue
            src.write_text(result.source)
            applied[key].extend(result.applied or ids)
    return dict(applied)


def _family_plan(planner, retrieval, family) -> list[str]:
    pool = [c for c in retrieval.candidates if c.pattern.family is family]
    return planner.plan(replace(retrieval, candidates=pool)).pattern_ids if pool else []


def opportunity(facts_by_fn, retrievers, planner, by_id) -> list[dict]:
    """Functions where joint and sequential planning can come apart, and why."""
    from solsmith.kg.schema import PatternFamily

    out = []
    for key, facts in facts_by_fn.items():
        free, guarded = retrievers[False].retrieve(facts), retrievers[True].retrieve(facts)
        gas = _family_plan(planner, free, PatternFamily.GAS)
        vuln = _family_plan(planner, free, PatternFamily.VULN)
        conflicts = [[g, v] for g in gas for v in vuln
                     if v in by_id[g].conflicts_with or g in by_id[v].conflicts_with]
        endangering = [g for g in gas if "endanger" in guarded.excluded.get(g, "")]
        if conflicts or endangering:
            out.append({"function": key, "conflicts": conflicts, "safety": endangering})
    return out


def run_contract(path: str, all_arms: bool = False) -> dict:
    """Scaffold once, then run every arm from the original source and judge each."""
    from slither import Slither

    from solsmith.agents.patcher import DeterministicPatcher
    from solsmith.kg.facts import extract_facts
    from solsmith.kg.patterns import load_patterns, load_preconditions
    from solsmith.kg.priors import PriorSet
    from solsmith.kg.schema import EquivalenceMode, PatternFamily
    from solsmith.measure.gas import measure_delta
    from solsmith.optimise import _verify, _write_gas_probe, select_target
    from solsmith.paths import ESS_PRIORS
    from solsmith.retrieval.planner import PatchPlanner
    from solsmith.retrieval.retriever import ConstrainedRetriever
    from solsmith.scaffold import make_project
    from solsmith.verify.equivalence import EquivalenceVerifier
    from solsmith.verify.forge import ForgeRunner
    from solsmith.verify.slither_delta import run_slither, security_delta

    t0 = time.time()
    source_path = Path(path)
    stem = source_path.stem
    row: dict = {"path": path, "contract": None, "opportunity": [], "arms": {},
                 "error": None}
    patterns, preconds = load_patterns(), load_preconditions()
    family_of = {p.id: p.family for p in patterns}
    by_id = {p.id: p for p in patterns}
    priors = PriorSet.load(ESS_PRIORS)
    retrievers = {s: ConstrainedRetriever(None, patterns, preconds, priors=priors,
                                          safety_edges=s) for s in (True, False)}
    planner = PatchPlanner(alpha=0.5, beta=0.5)
    patcher = DeterministicPatcher()

    work_root = Path(tempfile.mkdtemp(prefix="solsmith-rq2-"))
    try:
        original = source_path.read_text()
        work = work_root / "project"
        make_project(work, original, f"{stem}.sol")
        src = work / "src" / f"{stem}.sol"
        forge = ForgeRunner(work, contract_source=Path("src") / f"{stem}.sol")
        verifier = EquivalenceVerifier(work)
        compiled, errors = forge.build()
        if not compiled:
            raise RuntimeError(f"input contract does not compile: {errors[:1]}")
        findings = run_slither(src, None)
        analysis = Slither(str(src))
        contract = select_target(analysis, stem, findings)
        row["contract"] = contract
        _write_gas_probe(work, contract, None, analysis)
        baseline = forge.measure(contract)
        if not baseline.compiled:
            raise RuntimeError("baseline measurement failed: the gas probe did not build")
        facts_by_fn = extract_facts(str(src), None).for_contract(contract)
        row["opportunity"] = opportunity(facts_by_fn, retrievers, planner, by_id)
        if not row["opportunity"] and not all_arms:
            row["seconds"] = round(time.time() - t0, 1)
            return row
        # The actors every arm is judged by, per function: one for each repair retrieval
        # proposes there on the original. Judging by the patterns an arm *applied* would
        # give each arm its own adversary, and a different one -- `CashOut` closes its
        # reentrancy through an overflow guard (the re-entrant unwinding underflows and
        # reverts), which only the reentrancy actor can show, and an arm whose CEI
        # reorder did not apply would be judged by the arithmetic actor alone.
        judged_by = {
            key: sorted({c.pattern.id for s in (True, False)
                         for c in retrievers[s].retrieve(facts).candidates
                         if c.pattern.family is PatternFamily.VULN})
            for key, facts in facts_by_fn.items()}

        for arm in ARMS:
            src.write_text(original)
            forge.build()
            out: dict = {"applied": {}, "compiled": False, "functions": {},
                         "broken": False, "runtime_delta": None, "deploy_delta": None,
                         "refused": [], "resolved": [], "introduced": []}
            row["arms"][arm] = out
            try:
                applied = _apply_arm(arm, src, contract, patcher, retrievers, planner)
            except _PassBroke as exc:
                applied = exc.applied
                out["error"] = str(exc)[:300]
            except Exception as exc:                          # noqa: BLE001
                out["error"] = f"{type(exc).__name__}: {exc}"[:300]
                continue
            out["applied"] = applied
            final = src.read_text()
            if not applied:
                out["compiled"] = True
                continue
            out["compiled"] = False if out.get("error") else forge.build()[0]
            if not out["compiled"]:
                # Every function it touched is reported, so a composite that does not
                # build is a visible outcome in the comparison, not an absence.
                out["functions"] = {k: {"patterns": p, "verdict": "does not compile"}
                                    for k, p in applied.items()}
                out["broken"] = True
                continue
            after = forge.measure(contract)
            delta = measure_delta(baseline, after)
            out.update(runtime_delta=delta.runtime_delta, deploy_delta=delta.deploy_delta,
                       refused=list(getattr(delta, "refused", [])))
            try:
                sec = security_delta(findings, run_slither(src, None))
                out["resolved"] = [f.get("check") for f in sec.resolved]
                out["introduced"] = [f.get("check") for f in sec.introduced]
            except Exception as exc:                          # noqa: BLE001
                out["slither_error"] = f"{type(exc).__name__}: {exc}"[:200]

            for key, pids in applied.items():
                facts = facts_by_fn.get(key)
                if facts is None:
                    out["functions"][key] = {"patterns": pids, "verdict": "unjudged",
                                             "why": "not a function of the original"}
                    continue
                repair = any(family_of.get(p) is PatternFamily.VULN for p in pids)
                actors = sorted(set(pids) | set(judged_by.get(key, []))) if repair else pids
                plan = SimpleNamespace(pattern_ids=list(actors), equivalence_mode=(
                    EquivalenceMode.CONDITIONAL if repair else EquivalenceMode.STRICT))
                try:
                    eq = _verify(verifier, work, contract, plan, original, final, findings,
                                 facts, None, drain_hint=facts.signature.split(".")[-1],
                                 symbolic=False)
                except Exception as exc:                      # noqa: BLE001
                    out["functions"][key] = {"patterns": pids, "verdict": "unjudged",
                                             "why": f"{type(exc).__name__}: {exc}"[:200]}
                    continue
                verdict = {
                    "patterns": pids, "mode": plan.equivalence_mode.value,
                    "verdict": eq.verdict, "benign_equiv": eq.benign_equivalent,
                    "locked_out": eq.locked_out,
                    "exploit_closed": bool(eq.adversarial_divergent) if repair else None,
                    "blind": eq.adversarial_blind, "summary": eq.summary(),
                }
                out["functions"][key] = verdict
                # Broken means honest behaviour changed: a benign divergence or an
                # ordinary caller refused. An exploit left open is a vacuous repair,
                # counted apart -- the contract still does what it did.
                if eq.strongest_conclusive is not None and not eq.benign_equivalent:
                    out["broken"] = True
    except Exception as exc:                                  # noqa: BLE001
        row["error"] = f"{type(exc).__name__}: {exc}"[:300]
    finally:
        shutil.rmtree(work_root, ignore_errors=True)
    row["seconds"] = round(time.time() - t0, 1)
    return row


def summarise(rows: list[dict]) -> dict:
    s: dict = {
        "contracts": len(rows),
        "errors": sum(bool(r["error"]) for r in rows),
        "with_opportunity": sum(bool(r["opportunity"]) for r in rows),
        "opportunity_functions": sum(len(r["opportunity"]) for r in rows),
    }
    for arm in ARMS:
        c: Counter = Counter()
        for r in rows:
            a = r["arms"].get(arm)
            if not a:
                continue
            c["contracts"] += 1
            c["changed"] += bool(a["applied"])
            c["compiled"] += bool(a["applied"]) and a["compiled"]
            c["broken"] += a["broken"]
            c["runtime_delta"] += a["runtime_delta"] or 0
            for f in a["functions"].values():
                c[f"fn_{f['verdict']}"] += 1
                if f.get("mode") == "CONDITIONAL":
                    c["repairs_judged"] += 1
                    c["exploits_closed"] += bool(f.get("exploit_closed"))
        s[arm] = dict(c)
    return s


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", type=Path, default=Path("corpus/smartbugs"))
    ap.add_argument("--all", action="store_true",
                    help="run the arms on every contract, not only where they can differ")
    ap.add_argument("--only", nargs="*", default=[], help="file names to run")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    from solsmith.eval.provenance import freeze_pipeline_digest, stamp
    freeze_pipeline_digest()

    files = sorted(args.corpus.rglob("*.sol"))
    if args.only:
        files = [f for f in files if f.name in set(args.only)]
    print(f"{len(files)} contracts; arms where joint and sequential can differ", flush=True)

    rows = []
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        futs = {pool.submit(run_contract, str(f), args.all): f for f in files}
        for i, fut in enumerate(as_completed(futs), 1):
            r = fut.result()
            rows.append(r)
            tag = r["error"] or "  ".join(
                f"{a}:{'BROKEN' if v['broken'] else 'ok'}" for a, v in r["arms"].items()
            ) or "no opportunity"
            print(f"  [{i:3}/{len(files)}] {futs[fut].name[:40]:40} {tag[:90]}", flush=True)
    rows.sort(key=lambda r: r["path"])

    summary = summarise(rows)
    args.out.write_text(json.dumps({
        "run": stamp("run_rq2_corpus.py", corpus=str(args.corpus), all_arms=args.all,
                     arms=list(ARMS), patcher="deterministic", symbolic=False),
        "summary": summary, "rows": rows}, indent=1))
    print(json.dumps(summary, indent=1))
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
