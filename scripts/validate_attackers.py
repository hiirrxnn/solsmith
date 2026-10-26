#!/usr/bin/env python3
"""Does each adversarial actor actually exploit contracts known to be vulnerable?

    python scripts/validate_attackers.py --classes reentrancy,access_control
    python scripts/validate_attackers.py --jobs 5 --out attackers.json

The CONDITIONAL oracle asserts `exists x in Adversarial. C(x) != C'(x)` -- a repair only
counts if the exploit it closes was demonstrably open. That obligation is only as good as
the actor asserting it, and an actor that cannot exploit anything reports every repair in
its class as vacuous. The failure is silent and it is *conservative*: correct fixes get
rejected, so nothing ever looks broken, it just quietly never works.

Only the reentrancy actor had ever been shown to fire. This checks the rest against
SmartBugs, whose directory labels are ground truth that a contract *is* vulnerable to a
named class.

Method: synthesise a CONDITIONAL harness comparing each contract **against itself**. The
adversarial test then asserts two things about identical code, so exactly one of them
must fail, and which one is the measurement:

    "original was not exploitable"      -> the actor cannot reach the bug   (FALSE NEGATIVE)
    "patched contract remains exploitable" -> the actor exploited it        (ACTOR WORKS)

A compile error or a timeout is neither, and is reported separately rather than folded
into the failure count.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.eval.provenance import stamp
from solsmith.workers import worker_pool

# SmartBugs class -> the Slither detector that selects the matching actor.
#
# A class absent from this table has no actor, and that must be said rather than
# defaulted. `.get(cls, "reentrancy-eth")` used to stand here, which is the same
# fall-through the pipeline was found to have in docs/EXPERIMENTS.md: every class
# silently got an actor that reenters, and the numbers were filed under the class name
# that was asked for. This script exists to measure *per-class* reach, so mislabelling a
# class is not a detail -- it is the measurement.
CLASS_TO_DETECTOR = {
    "reentrancy": "reentrancy-eth",
    "access_control": "suicidal",
    "unchecked_low_level_calls": "unchecked-lowlevel",
    "bad_randomness": "weak-prng",
    "time_manipulation": "timestamp",
}


def probe(path_str: str, vuln_class: str) -> dict:
    """Run one contract's adversarial test against itself."""
    from slither import Slither

    from solsmith.kg.corpus import solc_for_pragma
    from solsmith.kg.schema import EquivalenceMode
    from solsmith.optimise import select_target
    from solsmith.scaffold import make_project
    from solsmith.verify import harness_gen
    from solsmith.verify.slither_delta import run_slither

    path = Path(path_str)
    row = {"path": path_str, "class": vuln_class, "verdict": "error", "detail": ""}
    t0 = time.time()
    work_root = Path(tempfile.mkdtemp(prefix="solsmith-atk-"))
    try:
        source = path.read_text(errors="replace")
        work = work_root / "p"
        make_project(work, source, "Target.sol")

        solc = solc_for_pragma(source)
        sl = Slither(str(work / "src" / "Target.sol"), **({"solc": str(solc)} if solc else {}))
        candidates = [c for c in sl.contracts if not c.is_interface
                      and harness_gen.entrypoints(c)]
        if not candidates:
            row["detail"] = "no fuzzable entrypoints"
            return row
        # The same selection the pipeline makes, from the same helper. Picking the
        # largest contract -- which this used to do -- selects the *attacker* on a file
        # that ships an exploit PoC beside its victim, because the PoC has the larger
        # surface. Slither's high/medium findings settle those, so they rank first.
        #
        # Using one rule in both places is the point rather than a tidy-up: this script's
        # reach figures and the pipeline's undecided rate disagreed for months, and part
        # of the reason was that the two were not measuring the same contracts.
        # Degrades to surface-only ranking rather than losing the contract: `run_slither`
        # raises when it cannot analyse, and a worse target still yields a measurement
        # while an exception yields none.
        try:
            findings = run_slither(work / "src" / "Target.sol",
                                   str(solc) if solc else None)
        except Exception:                                          # noqa: BLE001
            findings = []
        chosen = select_target(sl, candidates[0].name, findings)
        target = next(c for c in candidates if c.name == chosen)
        row["contract"] = target.name

        # Rewrite the file so the harness's contract name matches what it deploys.
        detector = CLASS_TO_DETECTOR[vuln_class]

        # `CONFIG.tools.forge`, not a bare name: `SOLSMITH_FOUNDRY_BIN` exists so a
        # specific Foundry build can be pinned, and this was the one caller that ignored
        # it -- so the reach table could be measured against a different toolchain than
        # the pipeline it is quoted alongside.
        from solsmith.config import CONFIG

        def run(hint: str, every_actor: bool = False) -> tuple[str, str]:
            shutil.rmtree(work / "test" / "solsmith", ignore_errors=True)
            harness = harness_gen.synthesise(
                work / "test" / "solsmith", target.name, EquivalenceMode.CONDITIONAL,
                source, source, target,
                [{"detector": detector, "target": target.name, "fn": hint or "probe"}],
                drain_hint=hint,
                pattern_ids=list(harness_gen.ATTACKER_BY_PATTERN) if every_actor else None)
            proc = subprocess.run(
                [CONFIG.tools.forge, "test", "--match-path", str(harness.relative_to(work)),
                 "--match-test", "testAdv"],
                cwd=work, capture_output=True, text=True, timeout=300, check=False)
            out = proc.stdout + proc.stderr
            # With every actor in one harness, each has its own test and one blind actor's
            # failure says nothing about the others: any test that robbed the original
            # decides it.
            if every_actor and "patched contract remains exploitable" in out:
                return "actor_fires", ""
            if "original was not exploitable" in out:
                return "actor_blind", ""
            if "patched contract remains exploitable" in out:
                return "actor_fires", ""
            if "Compiler run failed" in out or "Error (" in out:
                return "compile_error", out[-200:]
            if "No tests found" in out or "(0 total tests)" in out:
                return "no_adversarial_test", ""
            if "EvmError" in out or "FAIL" in out:
                # The adversarial test failed for a reason that is neither of the two
                # assertions -- the exploit path itself reverted. Distinct from the actor
                # being blind, and worth separating: it usually means the harness, not
                # the contract, refused something.
                return "attempt_reverted", out[-300:]
            return "error", out[-200:]

        # The actor aimed at each entrypoint in turn, the way the pipeline aims it at the
        # function under repair. Aimed at nothing in particular -- as this did -- it
        # drained whichever entrypoint the defaults picked, and so reported "no actor can
        # exploit this" on contracts the pipeline had just exploited through another
        # function: `WhaleGiveaway2.Command(address,bytes)` reached as its stored owner.
        # The undirected run comes first and decides the verdict unless an aimed one fires.
        row["verdict"], row["detail"] = run("")
        if row["verdict"] != "actor_fires":
            for ep in harness_gen.entrypoints(target):
                verdict, _ = run(ep.sig)
                if verdict == "actor_fires":
                    row["verdict"], row["detail"] = verdict, f"fires aimed at {ep.sig}"
                    break

        # Every actor the pipeline has, not only the class's. `verdict` stays the class
        # actor's, because per-class reach is what this script reports; `any_actor` is
        # the soundness cross-check's. The pipeline picks actors from Slither's findings
        # and the plan's patterns, not from the directory a file is filed under, so a
        # repair can close an exploit this script's class actor never looks for:
        # `lotto.sol`, filed as unchecked calls, falls to the access-control actor (a
        # stranger draining `withdrawLeftOver`), and `arbitrary_location_write_simple.sol`,
        # filed as access control, to the underflow one. Checked against the class actor
        # alone, both read as "repaired while no actor can exploit them" -- the one
        # disagreement that would mean the existential half was unsound.
        if row["verdict"] == "actor_fires":
            row["any_actor"] = "actor_fires"
        else:
            seen: list[str] = []
            for ep in [""] + [e.sig for e in harness_gen.entrypoints(target)]:
                verdict, _ = run(ep, every_actor=True)
                seen.append(verdict)
                if verdict == "actor_fires":
                    row["any_detail"] = f"fires aimed at {ep}" if ep else "fires"
                    break
            row["any_actor"] = ("actor_fires" if "actor_fires" in seen else
                                "actor_blind" if "actor_blind" in seen else seen[0])
    except subprocess.TimeoutExpired:
        row["verdict"] = "timeout"
    except Exception as exc:                                   # noqa: BLE001
        row["detail"] = f"{type(exc).__name__}: {exc}"[:200]
    finally:
        shutil.rmtree(work_root, ignore_errors=True)
        row["seconds"] = round(time.time() - t0, 1)
    return row


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", type=Path, default=Path("corpus/smartbugs"))
    ap.add_argument("--classes", default=",".join(CLASS_TO_DETECTOR))
    ap.add_argument("--limit", type=int, default=0, help="per class")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--out", type=Path, default=Path("attackers.json"))
    args = ap.parse_args()
    # Pin the provenance to the code as it is now; `stamp` runs at the end.
    from solsmith.eval.provenance import freeze_pipeline_digest
    freeze_pipeline_digest()

    requested = [c.strip() for c in args.classes.split(",") if c.strip()]
    unknown = [c for c in requested if c not in CLASS_TO_DETECTOR]
    if unknown:
        # Loud, and before any Foundry work. A class with no actor cannot be measured,
        # and quietly measuring a different actor under its name is worse than not
        # measuring it.
        print(f"no actor for {', '.join(unknown)}; known classes: "
              f"{', '.join(CLASS_TO_DETECTOR)}", file=sys.stderr)
        return 2

    jobs: list[tuple[str, str]] = []
    for cls in requested:
        files = sorted((args.corpus / cls).glob("*.sol"))
        if args.limit:
            files = files[:args.limit]
        jobs.extend((str(f), cls) for f in files)
    if not jobs:
        print("nothing to probe", file=sys.stderr)
        return 1

    print(f"probing {len(jobs)} contracts across "
          f"{len({c for _, c in jobs})} classes, {args.jobs} jobs\n")
    rows = []
    with worker_pool(args.jobs) as pool:
        futures = [pool.submit(probe, p, c) for p, c in jobs]
        for i, fut in enumerate(as_completed(futures), 1):
            row = fut.result()
            rows.append(row)
            print(f"  [{i:>3}/{len(jobs)}] {row['verdict']:<20} "
                  f"{row['class']:<26} {Path(row['path']).name[:40]}")

    by_class: dict[str, Counter] = {}
    for r in rows:
        by_class.setdefault(r["class"], Counter())[r["verdict"]] += 1

    print(f"\n{'class':<28} {'n':>4} {'fires':>7} {'blind':>7} {'other':>7}  reach")
    print("-" * 72)
    for cls, c in sorted(by_class.items()):
        n = sum(c.values())
        fires, blind = c["actor_fires"], c["actor_blind"]
        decided = fires + blind
        reach = f"{fires / decided:.0%}" if decided else "n/a"
        print(f"{cls:<28} {n:>4} {fires:>7} {blind:>7} {n - decided:>7}  {reach}")

    print("\nverdicts")
    for v, n in Counter(r["verdict"] for r in rows).most_common():
        print(f"  {v:<22} {n}")

    # Wrapped with the parameters it ran under. An artefact that does not record its own
    # configuration cannot be reproduced or compared: the RQ2b table drifted from this
    # file for months and there was no way to tell from the file whether it was the run
    # the prose described. Readers accept the bare list too, because artefacts written
    # before this change are still committed.
    args.out.write_text(json.dumps({
        "run": stamp("validate_attackers.py", corpus=str(args.corpus),
                     classes=requested, limit=args.limit, jobs=args.jobs),
        "rows": rows,
    }, indent=2))
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
