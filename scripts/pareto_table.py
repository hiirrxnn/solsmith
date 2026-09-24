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

A frontier is only interesting if the two objectives actually trade off *on the runs
measured*, and two quite different things flatten it. The plan may never change -- one
applicable pattern per function, or a gas candidate and a repair sitting on separate
functions where they never compete. Or the plan may change while the *patcher* cannot act
on the difference, which is a statement about the patcher rather than the contracts.

These rows cannot tell the two apart, so this script says so and points at the plan trace
that can (`solsmith frontier`), rather than asserting a mechanism it has no evidence for.
An earlier version of this file did assert one, and it was the wrong one: on `bench/vault`
the plan *does* shift at alpha=1.0, dropping `vuln.access_control_modifier` from
`Vault.withdraw` -- and nothing moves, because the rule-based patcher declines that
pattern on a contract with no owner-like state variable to guard against.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def load(path: Path) -> list[dict]:
    from solsmith.eval.provenance import rows_of

    # Either shape: the stamped `{"run", "rows"}` form, or the bare list written
    # before `run_pipeline.py` stamped its output.
    rows = rows_of(json.loads(path.read_text()))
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


def pct(value, digits: int = 0) -> str:
    """A percentage, or `n/a` when the rate had an empty denominator.

    `Metrics.orr` is `None` where no repair round ran at all, which is a different fact
    from every repair failing -- and printing the second when the first is true is the
    defect that made this distinction necessary. Formatting `None` with `:.0%` raises,
    so a renderer that has not thought about it fails loudly rather than quietly, which
    is the right way round but not a reason to leave it.
    """
    return "n/a" if value is None else f"{value:.{digits}%}"


def signed(value, digits: int = 4) -> str:
    """A signed percentage, or `n/a` where nothing was measured.

    `Metrics.mean_runtime_ratio` is `None` when no contract in the sweep produced a gas
    ratio at all. Formatted as a number that would print `+0.0000%`, which is exactly how
    a run that measured plenty and found no change prints -- so a sweep that measured
    nothing read as a flat frontier. This row is the one RQ5 is about, and the flatness
    is the finding, so the difference between the two matters more here than anywhere.
    """
    return "n/a" if value is None else f"{value:+.{digits}%}"


def render(rows: list[dict]) -> str:
    out: list[str] = []
    w = out.append
    w("\n## RQ5 -- the gas/security frontier\n")
    w(f"{len(rows)} weightings, alpha on gas and beta = 1 - alpha on security. "
      "Each row is a full pipeline run at that weighting, not a predicted plan.\n")
    w("| alpha | runtime gas | deploy gas | repairs (ORR) | no regression | JOR |")
    w("|---:|---:|---:|---:|---:|---:|")
    for r in rows:
        w(f"| {r['alpha']:.1f} | {signed(r['mean_runtime_ratio'])} "
          f"| {signed(r['mean_deploy_ratio'])} | {pct(r['orr'])} "
          f"| {pct(1 - r['regression_share'])} | {pct(r['jor'])} |")

    gas = [r["mean_runtime_ratio"] for r in rows
           if r["mean_runtime_ratio"] is not None]
    # An unmeasured rate is not a zero on the curve; drop those points rather than
    # drawing them at the bottom of the axis.
    sec = [r["orr"] for r in rows if r["orr"] is not None]
    w("")
    w(f"    gas      {spark(gas) if gas else '(no gas ratio was measured at any weighting)'}"
      f"   alpha 0 -> 1")
    w(f"    repairs  {spark(sec) if sec else '(no repair round ran at any weighting)'}")
    w("")

    moved_gas = bool(gas) and max(gas) - min(gas) > 1e-9
    moved_sec = bool(sec) and max(sec) - min(sec) > 1e-9
    if moved_gas or moved_sec:
        w("**The objectives trade off.** Moving weight from security to gas changes what "
          "the planner selects and therefore what is measured, which is the curve this "
          "question asks for.")
    else:
        w("**Flat.** Every weighting produced the same measured outcome. Two different "
          "things produce that, they are not distinguishable from these rows, and this "
          "script does not have the evidence to choose between them:\n")
        w("1. **The plan never changed.** Where only one pattern is applicable to a "
          "function, or where a contract's gas candidate and its repair sit on different "
          "functions and never compete for a slot, the planner selects the same set at "
          "every alpha. `bench/vault` is that shape by design -- it is RQ2's control, "
          "chosen because nothing interacts on it.")
        w("2. **The plan changed and the patcher could not act on the difference.** A "
          "weighting that drops a pattern changes nothing measurable if that pattern was "
          "a no-op on this contract anyway. This is the live case on `bench/vault`: "
          "`solsmith frontier` shows `Vault.withdraw` dropping "
          "`vuln.access_control_modifier` at alpha=1.0, and the rule-based patcher "
          "declines that pattern here regardless, because Vault declares no owner-like "
          "state variable for the guard to reference.")
        w("\nThe second is a statement about the *patcher*, not about the contracts, and "
          "it is the one that bites: a frontier cannot appear until the weighting moves "
          "a pattern the patcher will actually apply. Run `solsmith frontier <file>` to "
          "see which case holds -- it prints the plan per alpha and costs no Foundry "
          "time. Reporting the flat line is honest; asserting a cause this data cannot "
          "show would not be.")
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
