#!/usr/bin/env python3
"""RQ4a: does the LLM patcher earn its place?

    python scripts/run_corpus.py --corpus corpus/smartbugs/reentrancy --patcher llm         --out rq4a/full.json
    python scripts/run_corpus.py --corpus corpus/smartbugs/reentrancy --patcher raw_llm     --out rq4a/raw_llm.json
    python scripts/run_corpus.py --corpus corpus/smartbugs/reentrancy --patcher self_refine --out rq4a/self_refine.json
    python scripts/rq4a_table.py --dir rq4a

RQ4b asks whether each *component* of this system contributes; RQ4a asks the prior
question, which is whether the system is doing anything a well-prompted model does not do
by itself. It is the question a reviewer asks first and the one a paper is most tempted
to skip, because the honest answer can be uncomfortable: a bare model repairs
`simple_dao.sol` correctly -- reorders to checks-effects-interactions and checks the send
-- for about 500 tokens.

Three arms, one variable. `raw_llm` is single-pass with no plan, no library, no
preconditions, no KG references and no verifier feedback. `self_refine` iterates on its
own critique with no compiler, fuzzer or analyser. `llm` is the full system. Everything
downstream of the patch is identical in all three -- same target selection, same
generated harness, same tiered oracle, same funnel -- so what differs is how the patch
was produced and nothing else.

**Verified counts alone would be the wrong headline.** A baseline with no oracle cannot
ship an unsound patch through *this* funnel, because this funnel verifies everything; the
oracle is not part of the arm. So the interesting columns are how many rounds each arm
burns, how its failures are distributed between refuted and undecided, and what it costs
per verified repair. An arm that matches the full system's verified count while spending
three times the tokens has still lost, and an arm that beats it has genuinely won.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from run_ablation import comparable, effort_over, funnel_over

ARMS = ["llm", "raw_llm", "self_refine"]

# `effort_over` returns a `reasons` Counter, not pre-split columns. Naming the buckets
# here rather than reaching for `e.get("refuted", 0)` -- which would have rendered a
# silent zero in every row, since no such key exists.
# Every refutation `results_table.REFUTED` counts. The lock-out was missing: this tuple
# predates the probe, so the column read 0, 2 and 5 where the arms had been refuted 4, 11
# and 17 times, and RQ3 and RQ4a counted the same rounds two different ways.
REFUTED = ("equivalence: exploit not closed", "equivalence: benign divergence",
           "equivalence: honest caller locked out")
UNDECIDED = ("equivalence: actor blind (undecided)", "equivalence: inconclusive")


def bucket_sum(effort: dict, names: tuple[str, ...]) -> int:
    return sum(effort["reasons"][n] for n in names)


def load(dir_: Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for arm in ARMS:
        for stem in (arm, "full" if arm == "llm" else arm):
            p = dir_ / f"{stem}.json"
            if p.exists():
                out[arm] = json.loads(p.read_text())
                break
    if not out:
        raise SystemExit(f"no arm artefacts under {dir_} (expected {ARMS})")
    return out


def spend(res: dict, keep: set[str]) -> tuple[int, int, float | None]:
    rows = [r for r in res["rows"] if Path(r["path"]).name in keep]
    pt = sum(r.get("prompt_tokens") or 0 for r in rows)
    ct = sum(r.get("completion_tokens") or 0 for r in rows)
    costs = [r.get("usd_cost") for r in rows]
    # `None` means the model is unpriced, which is not the same as free. One unpriced row
    # makes the total unknown rather than smaller -- the distinction `eval/cost.py` exists
    # to preserve, and the one a `sum()` with a `or 0` would quietly destroy.
    total = None if any(c is None for c in costs) else sum(costs)
    return pt, ct, total


def per_verified(value, verified: int):
    if value is None or not verified:
        return None
    return value / verified


def fmt(value, digits: int = 0, dash: str = "n/a") -> str:
    if value is None:
        return dash
    return f"{value:,.{digits}f}"


def render(results: dict[str, dict]) -> str:
    out: list[str] = []
    w = out.append
    keep, dropped = comparable(results)
    w("\n## RQ4a -- does the LLM patcher earn its place?\n")
    w(f"{len(keep)} contracts every arm finished"
      + (f"; {len(dropped)} dropped (timed out in at least one arm)" if dropped else "")
      + ".\n")

    funnels = {a: funnel_over(r, keep) for a, r in results.items()}
    effort = {a: effort_over(r, keep) for a, r in results.items()}

    w("`refuted` is a patch the oracle disproved -- a benign divergence, an honest caller "
      "locked out, or an exploit left open. `undecided` is a round that concluded nothing, which is infrastructure or "
      "actor blindness and must not be read as either.\n")
    w("| arm | planned | patched | verified | rounds | no-op | refuted | undecided |")
    w("|---|---:|---:|---:|---:|---:|---:|---:|")
    for arm in ARMS:
        if arm not in results:
            continue
        f, e = funnels[arm], effort[arm]
        w(f"| `{arm}` | {f['planned']} | {f['patched']} | **{f['verified']}** "
          f"| {e['rounds']} | {e['no_op']} | {bucket_sum(e, REFUTED)} "
          f"| {bucket_sum(e, UNDECIDED)} |")
    w("")

    w("**What it cost.** Tokens are the whole spend of the arm, including "
      "`self_refine`'s critique and revision calls.\n")
    w("| arm | prompt | completion | USD | tokens / verified | USD / verified |")
    w("|---|---:|---:|---:|---:|---:|")
    for arm in ARMS:
        if arm not in results:
            continue
        pt, ct, usd = spend(results[arm], keep)
        v = funnels[arm]["verified"]
        w(f"| `{arm}` | {pt:,} | {ct:,} | {fmt(usd, 4)} "
          f"| {fmt(per_verified(pt + ct, v))} | {fmt(per_verified(usd, v), 4)} |")
    w("")

    full = funnels.get("llm")
    if full:
        for arm in ("raw_llm", "self_refine"):
            if arm not in funnels:
                continue
            d = full["verified"] - funnels[arm]["verified"]
            if d > 0:
                w(f"- The full system verifies **{d} more** than `{arm}` on the same "
                  f"{len(keep)} contracts.")
            elif d < 0:
                w(f"- `{arm}` verifies **{-d} more** than the full system. That is the "
                  f"result, and it is reportable: the machinery has to earn its place "
                  f"rather than be assumed into it.")
            else:
                w(f"- `{arm}` verifies **exactly as many** as the full system. Read the "
                  f"cost row before calling that a tie, and the rounds column before "
                  f"calling it a wash -- two arms can agree on outcomes and disagree "
                  f"entirely on what they spent reaching them.")
    w("")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", type=Path, default=Path("rq4a"))
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    text = render(load(args.dir))
    print(text)
    if args.out:
        args.out.write_text(text)
        print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
