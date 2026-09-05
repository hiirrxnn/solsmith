#!/usr/bin/env python3
"""Thesis-ready tables from the corpus artefacts.

    python scripts/results_table.py                       # both arms, markdown
    python scripts/results_table.py --format latex

Reads the committed `rq1-smartbugs-*.json` rather than re-running anything, so the
numbers in the write-up and the numbers in the repository cannot drift apart. Every
figure below is a count from those files; nothing here is typed by hand.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ARMS = {
    "deterministic": Path("rq1-smartbugs-deterministic.json"),
    "llm": Path("rq1-smartbugs-llm.json"),
}
BUCKETS = [
    ("patcher no-op", "no rule / no change"),
    ("equivalence: actor blind (undecided)", "undecided (actor could not exploit)"),
    ("equivalence: exploit not closed", "refuted (patch left it open)"),
    ("equivalence: benign divergence", "refuted (behaviour changed)"),
]


def load(path: Path) -> dict | None:
    return json.loads(path.read_text()) if path.exists() else None


def arm_stats(d: dict) -> dict:
    rows = d["rows"]
    c = Counter(x for r in rows for x in r["reject_reasons"])
    noop = c["patcher no-op"]
    rounds = sum(r["rounds"] for r in rows)
    acc = sum(r["accepted"] for r in rows)
    return {
        "contracts": len(rows), "rounds": rounds, "no_op": noop,
        "attempts": rounds - noop, "verified": acc,
        "survival": acc / max(rounds - noop, 1),
        "closed": sum(r["exploits_closed"] for r in rows),
        "buckets": c,
    }


def per_class(d: dict) -> dict[str, tuple[int, int, int]]:
    out: dict[str, list[int]] = {}
    for r in d["rows"]:
        e = out.setdefault(r["label"] or "(unlabelled)", [0, 0, 0])
        e[0] += 1
        e[1] += 1 if r["rounds"] else 0
        e[2] += 1 if r["accepted"] else 0
    return {k: tuple(v) for k, v in out.items()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--format", choices=["markdown", "latex"], default="markdown")
    args = ap.parse_args()

    arms = {name: load(p) for name, p in ARMS.items()}
    if not any(arms.values()):
        print("no artefacts found; run scripts/run_corpus.py first")
        return 1

    sep = " & " if args.format == "latex" else " | "
    end = r" \\" if args.format == "latex" else " |"
    def row(*cells: str) -> str:
        body = sep.join(cells)
        return (body + end) if args.format == "latex" else f"| {body}{end}"

    print("\n## RQ1/RQ4 — both arms\n")
    print(row("arm", "attempts", "no-op", "verified", "survival", "exploits closed"))
    if args.format == "markdown":
        print("|---|---:|---:|---:|---:|---:|")
    for name, d in arms.items():
        if not d:
            continue
        s = arm_stats(d)
        print(row(name, str(s["attempts"]), str(s["no_op"]), str(s["verified"]),
                  f"{s['survival']:.1%}", str(s["closed"])))

    print("\n## Why rounds were rejected\n")
    print(row("outcome", *[n for n, d in arms.items() if d]))
    if args.format == "markdown":
        print("|---|" + "---:|" * sum(1 for d in arms.values() if d))
    for key, label in BUCKETS:
        cells = [str(arm_stats(d)["buckets"][key]) for d in arms.values() if d]
        print(row(label, *cells))

    print("\n## Per class (contracts, planned, verified)\n")
    det = arms.get("deterministic")
    if det:
        print(row("class", "n", "planned", "verified", "rate"))
        if args.format == "markdown":
            print("|---|---:|---:|---:|---:|")
        for cls, (n, planned, ver) in sorted(
                per_class(det).items(), key=lambda kv: -kv[1][2]):
            print(row(cls, str(n), str(planned), str(ver), f"{ver / max(n, 1):.0%}"))

    print("\nEvery figure is a count from the artefacts in the repository root; "
          "nothing here is typed by hand.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
