#!/usr/bin/env python3
"""Stage 1: bootstrap the knowledge graph.

    python scripts/build_kg.py --init
    python scripts/build_kg.py --corpus ./corpus --solc 0.8.20

Loads the seed pattern library, validates referential integrity, then walks a corpus of
verified contracts to populate the code layer. Gas evidence is NOT written here -- it is
produced only by measured, equivalence-verified rounds in run_pipeline.py, so the graph
never contains an unverified saving.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.kg.patterns import (
    load_patterns,
    load_preconditions,
    load_security_properties,
    validate,
)
from solsmith.kg.store import GraphStore


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--init", action="store_true", help="create constraints and indexes")
    ap.add_argument("--wipe", action="store_true")
    ap.add_argument("--corpus", type=Path, help="directory of .sol files for the code layer")
    ap.add_argument("--solc", default="0.8.20")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    store = GraphStore()
    if args.wipe:
        store.wipe()
    if args.init:
        store.init_schema()

    props = load_security_properties()
    preconds = load_preconditions()
    patterns = load_patterns()

    errs = validate(patterns, preconds, props)
    if errs:
        print("pattern library FAILED validation:", file=sys.stderr)
        for e in errs:
            print("  -", e, file=sys.stderr)
        return 1

    for p in props:
        store.upsert_security_property(p)
    for c in preconds:
        store.upsert_precondition(c)
    for p in patterns:
        store.upsert_pattern(p)
    print(f"loaded {len(props)} properties, {len(preconds)} preconditions, "
          f"{len(patterns)} patterns")

    if args.corpus:
        from solsmith.kg.extract import extract_project
        files = sorted(args.corpus.rglob("*.sol"))
        if args.limit:
            files = files[:args.limit]
        ok = fail = 0
        for i, f in enumerate(files, 1):
            try:
                nodes, edges = extract_project(str(f), args.solc)
                store.upsert_code_graph(nodes, edges)
                ok += 1
            except Exception as exc:                      # noqa: BLE001
                fail += 1
                print(f"  [{i}/{len(files)}] skip {f.name}: {type(exc).__name__}",
                      file=sys.stderr)
            if i % 100 == 0:
                print(f"  {i}/{len(files)} ok={ok} fail={fail}")
        print(f"code layer: {ok} contracts loaded, {fail} skipped")

    store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
