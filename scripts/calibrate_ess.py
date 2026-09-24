#!/usr/bin/env python3
"""BUILD_ORDER step 3b: measure seed priors for the Empirical Saving Score.

    python scripts/calibrate_ess.py --bench bench --out .ess-priors.json

Applies each gas pattern **in isolation** on every calibration project, measures the
resulting gas delta with the validated Foundry harness, and records the median as a
prior. Isolation matters: a round applying several patterns yields a joint delta that
cannot be attributed cleanly, which is the same attribution problem `measure.gas`
documents for the main loop, and a calibration run is the one place it is cheap to
avoid entirely.

Nothing is recorded unless the round compiled, kept the author's tests green, and passed
its equivalence check. An unverified saving is not a saving, so a pattern that cannot be
applied safely on the calibration corpus keeps a prior of zero and stays unranked --
which is the correct outcome, not a gap to paper over.

With `--neo4j` the same measurements are also written as `Instance` nodes, so the graph
and the portable priors file never disagree.
"""
from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.agents.patcher import DeterministicPatcher, PatcherAgent
from solsmith.kg.facts import extract_facts
from solsmith.kg.patterns import load_patterns, load_preconditions
from solsmith.kg.priors import PriorSet
from solsmith.kg.schema import PatternFamily
from solsmith.measure.gas import feed_evidence, measure_delta
from solsmith.paths import ESS_PRIORS
from solsmith.retrieval.constraints import evaluate
from solsmith.verify.forge import ForgeRunner


def contract_path(project: Path, contract: str) -> Path:
    for c in (project / "src" / f"{contract}.sol", project / f"{contract}.sol"):
        if c.exists():
            return c
    hits = [p for p in project.rglob(f"{contract}.sol") if "lib/" not in str(p)]
    if not hits:
        raise RuntimeError(f"cannot locate {contract}.sol under {project}")
    return hits[0]


def applicable(pattern, facts, preconds) -> bool:
    """Whether every REQUIRES precondition holds for this function."""
    for cid in pattern.requires:
        pc = preconds.get(cid)
        if pc is None:
            return False
        try:
            if not evaluate(pc.id, pc.evaluator, pc.params, facts):
                return False
        except KeyError:
            return False
    return True


def verify_equivalence(work: Path, contract: str, original: str, patched: str,
                       pattern_id: str, solc: str | None):
    """STRICT differential check on an isolated calibration round.

    STRICT because calibration only ever applies gas patterns, which owe full
    observational equivalence. Returns None if the harness could not be built or run --
    distinct from a harness that ran and found a divergence.
    """
    from slither import Slither

    from solsmith.kg.schema import EquivalenceMode
    from solsmith.verify import harness_gen
    from solsmith.verify.equivalence import ComparisonPolicy, EquivalenceVerifier

    harness_dir = work / "test" / "solsmith"
    shutil.rmtree(harness_dir, ignore_errors=True)
    try:
        sl = Slither(str(contract_path(work, contract)), **({"solc": solc} if solc else {}))
        target = next((c for c in sl.contracts if c.name == contract), None)
        harness = harness_gen.synthesise(
            harness_dir, contract, EquivalenceMode.STRICT, original, patched, target, [])
        return EquivalenceVerifier(work).verify(
            mode=EquivalenceMode.STRICT,
            harness_path=harness.relative_to(work),
            policy=ComparisonPolicy.for_plan([pattern_id]),
        )
    except Exception:                                  # noqa: BLE001
        return None


def calibrate_project(project: Path, contract: str, patcher, patterns, preconds,
                      priors: PriorSet, solc: str | None, verbose: bool, store=None) -> int:
    """Measure every applicable gas pattern in isolation. Returns rounds recorded."""
    recorded = 0
    work_root = Path(tempfile.mkdtemp(prefix="solsmith-cal-"))
    work = work_root / project.name
    shutil.copytree(project, work, symlinks=True)
    try:
        shutil.rmtree(work / "test" / "solsmith", ignore_errors=True)
        src = contract_path(work, contract)
        forge = ForgeRunner(work, contract_source=src.relative_to(work))
        baseline = forge.measure(contract)
        if not baseline.compiled or baseline.failures:
            print(f"  {project.name}: baseline not green, skipping", file=sys.stderr)
            return 0

        extraction = extract_facts(str(src), solc)
        original = src.read_text()

        for key, facts in extraction.for_contract(contract).items():
            for pattern in patterns:
                if pattern.family is not PatternFamily.GAS:
                    continue
                if not applicable(pattern, facts, preconds):
                    continue

                plan = type("P", (), {"pattern_ids": [pattern.id],
                                      "patches": [], "objective": 0.0})()
                result = patcher.apply(plan, facts, original, contract,
                                       facts.holds_properties)
                if result.source.strip() == original.strip():
                    if verbose:
                        print(f"    {key} :: {pattern.id}: patcher no-op")
                    continue

                src.write_text(result.source)
                try:
                    after = forge.measure(contract, stop_on_failure=True)
                    if not after.compiled or after.failures:
                        if verbose:
                            print(f"    {key} :: {pattern.id}: REJECTED "
                                  f"({'compile' if not after.compiled else 'tests'})")
                        continue

                    # Same bar as the main loop. Passing the author's tests is not
                    # equivalence -- it is passing the tests the author happened to
                    # write, which is precisely the weaker guarantee SolAgent settles
                    # for and this project exists to improve on.
                    report = verify_equivalence(work, contract, original, result.source,
                                                pattern.id, solc)
                    if report is None or not report.verified:
                        if verbose:
                            detail = report.summary() if report else "harness failed"
                            print(f"    {key} :: {pattern.id}: NOT EQUIVALENT ({detail})")
                        continue

                    delta = measure_delta(baseline, after)
                    priors.record(pattern.id, delta.runtime_delta, delta.deploy_delta,
                                  extraction.solc_version, source=str(project))
                    recorded += 1
                    tier = (report.strongest_conclusive.value
                            if report.strongest_conclusive else None)
                    print(f"    {key} :: {pattern.id}: {delta.summary()} | tier={tier}")

                    if store is not None:
                        feed_evidence(store, [pattern.id], delta, original,
                                      result.source, extraction.solc_version,
                                      equivalence_verified=True, equivalence_tier=tier,
                                      source_repo=str(project))
                finally:
                    src.write_text(original)
                    shutil.rmtree(work / "test" / "solsmith", ignore_errors=True)
        forge.build()
    finally:
        shutil.rmtree(work_root, ignore_errors=True)
    return recorded


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bench", type=Path, default=Path("bench"))
    ap.add_argument("--project", type=Path)
    ap.add_argument("--contract", default=None)
    ap.add_argument("--solc", default=None)
    ap.add_argument("--patcher", choices=["llm", "deterministic"], default="deterministic")
    ap.add_argument("--out", type=Path, default=ESS_PRIORS)
    ap.add_argument("--neo4j", action="store_true",
                    help="also write measurements as Instance nodes")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    projects = ([(args.project, args.contract or args.project.name.title())]
                if args.project
                else [(p, p.name.title()) for p in sorted(args.bench.iterdir())
                      if p.is_dir()])

    patcher = DeterministicPatcher() if args.patcher == "deterministic" else PatcherAgent()
    patterns = load_patterns()
    preconds = {c.id: c for c in load_preconditions()}
    priors = PriorSet.load(args.out)

    store = None
    if args.neo4j:
        from solsmith.kg.store import GraphStore
        store = GraphStore()

    total = 0
    for project, contract in projects:
        print(f"{project} :: {contract}")
        total += calibrate_project(project, contract, patcher, patterns, preconds,
                                   priors, args.solc, args.verbose, store)

    if store:
        store.close()
    priors.save(args.out)
    print(f"\nrecorded {total} isolated measurements over {len(projects)} project(s)")
    for pid, prior in sorted(priors.items()):
        score, n = prior.score(prior.solc_version)
        print(f"  {pid:<34} median={prior.median_runtime():+.0f} n={n} score={score:+.3f}")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
