#!/usr/bin/env python3
"""Rebuild the portable ESS priors from the graph's measured evidence.

    python scripts/sync_priors.py                 # writes .ess-priors.json
    python scripts/sync_priors.py --check         # exits 1 if stale, writes nothing

`.ess-priors.json` is a mirror of the `Instance -[:EVIDENCE_FOR]-> Pattern` subgraph, so
that the planner scores the same evidence whether or not a database is reachable. Since
`optimise` now records an Instance for every accepted round, the mirror goes stale through
ordinary use -- and a stale mirror is silent, it simply answers a different number on the
machines with no Neo4j. `--check` is the CI form of that question.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.kg.priors import PriorSet
from solsmith.kg.store import GraphStore

SOLC = "0.8.20"          # only affects the displayed score, not what is written


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=Path(".ess-priors.json"))
    ap.add_argument("--check", action="store_true",
                    help="report drift and exit non-zero; do not write")
    ap.add_argument("--shrink", action="store_true",
                    help="allow the write even where the graph has fewer observations "
                         "than the file (default: refuse, since that is usually a graph "
                         "the file did not come from)")
    args = ap.parse_args()

    store = GraphStore()
    fresh = PriorSet.from_graph(store)
    store.close()

    current = PriorSet.load(args.out)
    patterns = sorted(set(fresh) | set(current))
    drift = []

    print(f"{'pattern':<34} {'file':>18}  {'graph':>18}")
    print(f"{'':<34} {'n    score':>18}  {'n    score':>18}")
    print("-" * 76)
    for pid in patterns:
        f_score, f_n = current.score(pid, SOLC)
        g_score, g_n = fresh.score(pid, SOLC)
        # `+ 0.0` normalises -0.0, which prints as "-0.0" and reads as a difference.
        f_score, g_score = f_score + 0.0, g_score + 0.0
        flag = "" if (round(f_score, 3), f_n) == (round(g_score, 3), g_n) else "  DRIFT"
        if flag:
            drift.append(pid)
        print(f"{pid:<34} {f_n:>3} {f_score:>13.1f}  {g_n:>3} {g_score:>13.1f}{flag}")

    if not patterns:
        print("  (no measured evidence on the graph yet)")

    if args.check:
        print(f"\n{len(drift)} pattern(s) drifted" if drift else "\nin sync")
        return 1 if drift else 0

    # Refuse to overwrite measurements with fewer measurements.
    #
    # `--check` fails on a freshly created graph and the documented remedy is to run this
    # script, which writes graph -> file. On a machine whose graph is newer than the
    # committed priors that silently *replaces* evidence with less of it: here it would
    # take `gas.storage_to_memory_cache` from 3 observations to 2, and that pattern is the
    # only one in the library with a real measured saving -- the one whose loss makes the
    # gas half of the objective go quiet. Following the instructions would have degraded a
    # committed measurement and reported success.
    lost = {pid: (current.score(pid, SOLC)[1], fresh.score(pid, SOLC)[1])
            for pid in patterns
            if fresh.score(pid, SOLC)[1] < current.score(pid, SOLC)[1]}
    if lost and not args.shrink:
        print("\nrefusing to write: the graph holds *fewer* observations than the file "
              "for", file=sys.stderr)
        for pid, (was, now) in sorted(lost.items()):
            print(f"  {pid}: {was} -> {now}", file=sys.stderr)
        print("\nThat is usually a graph this file did not come from -- a fresh database, "
              "or one wiped between ablation arms -- rather than evidence being retracted. "
              "Give the graph the same calibration first:\n"
              "  python scripts/calibrate_ess.py --bench bench --neo4j\n"
              "or pass --shrink if the smaller number really is the current evidence.",
              file=sys.stderr)
        return 2

    fresh.save(args.out)
    print(f"\nwrote {args.out}  ({len(fresh)} patterns, "
          f"{sum(p.n for p in fresh.values())} observations)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
