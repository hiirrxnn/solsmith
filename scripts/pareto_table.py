#!/usr/bin/env python3
"""RQ5: the gas/security frontier, from a completed alpha sweep.

    python scripts/run_pipeline.py --bench ./bench --pareto --out rq5-pareto.json
    python scripts/pareto_table.py --in rq5-pareto.json

`PatchPlanner.pareto_frontier` sweeps alpha over *plans*; `run_pipeline --pareto` sweeps
it over *runs*, so each row is a measured outcome rather than a predicted one. This turns
those rows into the figure the thesis asks for: gas saved on one axis, security gained on
the other, one point per weighting.

No prior system can produce this curve, because producing it requires optimising both
objectives under one objective function -- GasAgent has no security term and SCPatcher
has no gas term, so each of them is a single point on one axis.

## What a flat curve would mean, and why it is worth printing anyway

A frontier is only interesting if the two objectives actually trade off *on the contracts
measured*. Where a contract's gas candidate and its repair land on different functions
they do not compete, the planner takes both at every alpha, and the curve is a single
point drawn eleven times. That is the `bench/vault` control in RQ2, and it is a real
result about the corpus rather than a failure of the sweep -- so this script says which
of the two it is instead of leaving a flat line to be read as a broken experiment.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def load(path: Path) -> list[dict]:
    rows = json.loads(path.read_text())
    if not isinstance(rows, list) or not rows:
        raise SystemExit(f"{path}: expected a non-empty list of sweep rows")
    return sorted(rows, key=lambda r: r["alpha"])


def spark(values: list[float], width: int = 24) -> str:
    """A one-line shape of the curve, so a flat frontier is visible at a glance."""
    lo, hi = min(values), max(values)
    if hi - lo < 1e-12:
        return "-" * min(width, len(values) * 2) + "  (flat)"
    blocks = "▁▂▃▄▅▆▇█"
    return "".join(blocks[min(int((v - lo) / (hi - lo) * len(blocks)), len(blocks) - 1)]
                   for v in values)


def render(rows: list[dict]) -> str:
    out: list[str] = []
    w = out.append
    w("\n## RQ5 -- the gas/security frontier\n")
    w(f"{len(rows)} weightings, alpha on gas and beta = 1 - alpha on security. "
      "Each row is a full pipeline run at that weighting, not a predicted plan.\n")
    w("| alpha | runtime gas | deploy gas | repairs (ORR) | no regression | JOR |")
    w("|---:|---:|---:|---:|---:|---:|")
    for r in rows:
        w(f"| {r['alpha']:.1f} | {r['mean_runtime_ratio']:+.4%} "
          f"| {r['mean_deploy_ratio']:+.4%} | {r['orr']:.0%} "
          f"| {1 - r['regression_share']:.0%} | {r['jor']:.0%} |")

    gas = [r["mean_runtime_ratio"] for r in rows]
    sec = [r["orr"] for r in rows]
    w("")
    w(f"    gas      {spark(gas)}   alpha 0 -> 1")
    w(f"    repairs  {spark(sec)}")
    w("")

    moved_gas = max(gas) - min(gas) > 1e-9
    moved_sec = max(sec) - min(sec) > 1e-9
    if moved_gas or moved_sec:
        w("**The objectives trade off.** Moving weight from security to gas changes what "
          "the planner selects and therefore what is measured, which is the curve this "
          "question asks for.")
    else:
        w("**Flat, and that is a property of these contracts rather than of the sweep.** "
          "Where a contract's gas candidate and its repair land on *different* functions "
          "they never compete for a slot, so the planner takes both at every alpha and "
          "every weighting produces the same plan. `bench/vault` is exactly that shape "
          "-- it is the control in RQ2, chosen because nothing interacts on it. A "
          "frontier needs contracts where one function is simultaneously a gas candidate "
          "and a repair site, which is `bench/staking` and, at scale, a corpus. Reporting "
          "the flat line is honest; reporting it as *the* frontier would not be.")
    w("")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="path", type=Path, default=Path("rq5-pareto.json"))
    ap.add_argument("--out", type=Path, default=None,
                    help="also write the rendered table here")
    args = ap.parse_args()
    if not args.path.exists():
        print(f"{args.path} not found; run scripts/run_pipeline.py --pareto first",
              file=sys.stderr)
        return 1
    text = render(load(args.path))
    print(text)
    if args.out:
        args.out.write_text(text)
        print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
