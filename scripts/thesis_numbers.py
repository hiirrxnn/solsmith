"""Write docs/thesis/generated.tex: every measured figure the thesis quotes, as a macro.

The results chapter names no number of its own. A figure typed into a chapter is the same
thing that kept going stale in the docs, and this document is the one that gets examined,
so it reads them from the artefacts through the functions `results_table.py` already
checks. Re-run it after a campaign:

    python scripts/thesis_numbers.py            # write
    python scripts/thesis_numbers.py --check    # fail if the file is out of date

Refuses a partial arm for the reason `results_table.py` does: a quota-aborted artefact is
a checkpoint, not a measurement.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import results_table as rt

OUT = Path("docs/thesis/generated.tex")
CLASSES = {
    "unchecked_low_level_calls": "Unchecked low-level calls", "reentrancy": "Reentrancy",
    "access_control": "Access control", "arithmetic": "Arithmetic",
    "bad_randomness": "Bad randomness", "denial_of_service": "Denial of service",
    "time_manipulation": "Time manipulation", "front_running": "Front running",
    "other": "Other", "short_addresses": "Short addresses",
}
ABLATIONS = (
    ("full", "None (full system)"), ("no_outer_loop", "Behavioural oracle (outer loop)"),
    ("no_planner", "Planner"), ("no_constraints", "Precondition filter"),
    ("no_safety_edges", "Safety edges"), ("no_code_rag", "Code retrieval"),
    ("no_symbolic", "Symbolic tier"),
)


def macro(name: str, value: object) -> str:
    return rf"\newcommand{{\{name}}}{{{value}}}"


def n(value: float) -> str:
    """A figure with thousands separators, in the form LaTeX sets without complaint."""
    return f"{value:,}".replace(",", "{,}")


def repairs(rows: list[dict]) -> int:
    return sum(1 for r in rows if r.get("exploits_closed", 0))


def verified(rows: list[dict]) -> int:
    return sum(1 for r in rows if r.get("accepted", 0))


def rows_of(path: str) -> list[dict]:
    return json.loads(Path(path).read_text())["rows"]


def arm(prefix: str, d: dict) -> list[str]:
    st, bl, co = rt.arm_stats(d), rt.blindness(d), rt.cost(d)
    undecided = st["buckets"]["equivalence: actor blind (undecided)"]
    tiers = [t for r in d["rows"] for t in r.get("tiers", [])]
    out = [
        macro(f"{prefix}Repairs", repairs(d["rows"])),
        macro(f"{prefix}Verified", d["summary"]["funnel"]["verified"]),
        macro(f"{prefix}Exploits", d["summary"]["exploits_closed"]),
        macro(f"{prefix}Resolved", d["summary"]["findings_resolved"]),
        macro(f"{prefix}Accepted", st["verified"]),
        macro(f"{prefix}Attempts", n(st["attempts"])),
        macro(f"{prefix}Noop", n(st["no_op"])),
        macro(f"{prefix}Rounds", n(st["rounds"])),
        macro(f"{prefix}Survival", f"{100 * st['survival']:.1f}\\%"),
        macro(f"{prefix}Shipped", bl["shipped"]),
        macro(f"{prefix}Refuted", bl["refuted"]),
        macro(f"{prefix}RefutedShare", f"{100 * bl['refuted'] / bl['shipped']:.0f}\\%"),
        macro(f"{prefix}Vacuous", bl["vacuous"]),
        macro(f"{prefix}Benign", bl["benign divergence"]),
        macro(f"{prefix}Lockout", bl["lock-out"]),
        macro(f"{prefix}Undecided", undecided),
        macro(f"{prefix}TierThree", sum(t == "T3_SYMBOLIC" for t in tiers)),
        macro(f"{prefix}Compile", rt.compile_failures(d)),
        macro(f"{prefix}MedianS", f"{co['median_s']:.0f}"),
        macro(f"{prefix}MeanS", f"{co['mean_s']:.0f}"),
        macro(f"{prefix}SecondsPerRepair", n(round(co["s_per_repair"] or 0))),
        macro(f"{prefix}Tokens", n(co["tokens"])),
        macro(f"{prefix}TokensPerRepair", n(round(co["tokens_per_repair"] or 0))),
        macro(f"{prefix}UsdPerRepair",
              "n/a" if co["usd_per_repair"] is None else f"\\${co['usd_per_repair']:.3f}"),
    ]
    return out


def class_rows(d: dict) -> str:
    table = rt.per_class_repairs(d)
    out = []
    for key, label in sorted(CLASSES.items(), key=lambda kv: -table[kv[0]][0]):
        total, planned, repaired, gas_only = table[key]
        share = f"{100 * repaired / total:.0f}\\%"
        out.append(f"{label} & {total} & {planned} & {repaired} & {share} & {gas_only} "
                   r"\\ \hline")
    return "\n".join(out)


def funnel_coords(d: dict) -> str:
    f = d["summary"]["funnel"]
    names = ("Verified", "Patched", "Planned", "Compiled", "Parsed", "Discovered")
    return " ".join(f"({f[k.lower()]},{k})" for k in reversed(names))


def rq2_rows() -> str:
    d = json.loads(Path("rq2-corpus.json").read_text())
    label = {"joint": "Joint", "gas_first": "Gas first", "vuln_first": "Security first"}
    out = []
    for name in d["run"].get("arms") or list(label):
        got = [rt._rq2_outcome(f) for r in d["rows"]
               for f in r["arms"].get(name, {}).get("functions", {}).values()]
        out.append(f"{label[name]} & {got.count('upheld')} & {got.count('vacuous')} & "
                   f"{got.count('benign divergence')} & {got.count('lock-out')} & "
                   rf"{got.count('undecided')} \\ \hline")
    return "\n".join(out)


def ablation_rows() -> str:
    full = rows_of("rq4/rq4-full.json")
    base = repairs(full)
    out = []
    for name, label in ABLATIONS:
        rows = rows_of(f"rq4/rq4-{name}.json")
        unsound = sum(r.get("unsound", 0) for r in rows)
        got = repairs(rows)
        delta = "--" if name == "full" else f"{got - base:+d}".replace("+0", "0")
        if name in ("no_outer_loop", "no_symbolic"):
            delta = "not comparable"
        rounds = sum(r["rounds"] for r in rows) - sum(
            x == "patcher no-op" for r in rows for x in r["reject_reasons"])
        out.append(rf"{label} & {got} & {delta} & {rounds} & {unsound or '--'} \\ \hline")
    return "\n".join(out)


def seed_rows() -> tuple[str, str]:
    seen = []
    for path in sorted(rt.SEED_DIR.glob("seed-*.json")):
        d = json.loads(path.read_text())
        st, bl = rt.arm_stats(d), rt.blindness(d)
        seen.append((st["verified"], bl["refuted"],
                     st["buckets"]["equivalence: actor blind (undecided)"]))
    verified_range = sorted({s[0] for s in seen})
    return (f"{verified_range[0]}" if len(verified_range) == 1
            else f"{verified_range[0]}--{verified_range[-1]}", str(len(seen)))


def variance_range() -> str:
    got = [repairs(rows_of(str(p))) for p in sorted(rt.VARIANCE_DIR.glob("llm-rep*.json"))]
    return f"{min(got)}--{max(got)}" if got else "n/a"


def rq4a_rows() -> list[str]:
    """RQ4a's three arms, through `rq4a_table.py`'s own functions so the two cannot disagree."""
    import rq4a_table as rq

    results = rq.load(Path("rq4a"))
    keep, _ = rq.comparable(results)
    out = []
    for arm, prefix in (("llm", "fullLlm"), ("raw_llm", "raw"), ("self_refine", "self")):
        effort, funnel = rq.effort_over(results[arm], keep), rq.funnel_over(results[arm], keep)
        prompt, completion, _ = rq.spend(results[arm], keep)
        out += [macro(f"{prefix}Refuted", rq.bucket_sum(effort, rq.REFUTED)),
                macro(f"{prefix}TokensPerVerified", n(round((prompt + completion) / funnel["verified"])))]
    return out


def render() -> str:
    arms = {k: rt.load(Path(v)) for k, v in rt.ARMS.items()}
    quota = rt.aborted(arms)
    if quota:
        raise SystemExit(f"refusing to publish a partial arm: {quota}")
    det, llm = arms["deterministic"], arms["llm"]
    fixed = [{r["path"] for r in x["rows"] if r.get("exploits_closed")} for x in (det, llm)]
    unchecked_full = rows_of("rq4-unchecked/rq4-full.json")
    unchecked_loose = rows_of("rq4-unchecked/rq4-no_outer_loop.json")
    seeds_verified, seeds_n = seed_rows()
    lines = ["% Generated by scripts/thesis_numbers.py. Do not edit by hand."]
    lines += arm("rl", det) + arm("ll", llm)
    f = det["summary"]["funnel"]
    lines += [
        macro("funnelCoords", funnel_coords(det)),
        macro("funnelPlanned", f["planned"]),
        macro("classRows", class_rows(det)),
        macro("rqTwoRows", rq2_rows()),
        macro("ablationRows", ablation_rows()),
        macro("repairBoth", len(fixed[0] & fixed[1])),
        macro("repairOnlyRules", len(fixed[0] - fixed[1])),
        macro("repairOnlyModel", len(fixed[1] - fixed[0])),
        macro("uncheckedRepairs", repairs(unchecked_full)),
        macro("uncheckedShippedRefuted", sum(r.get("unsound", 0) for r in unchecked_loose)),
        macro("uncheckedShippedUndecided", sum(r.get("unchecked", 0) for r in unchecked_loose)),
        macro("reentrancyRepairs", repairs(rows_of("rq4/rq4-full.json"))),
        macro("plannerRepairs", repairs(rows_of("rq4/rq4-no_planner.json"))),
        macro("feedbackShape", repairs(rows_of("rq4-feedback/rq4-full.json"))),
        macro("feedbackRequires", repairs(rows_of("rq4-feedback-requires/rq4-full.json"))),
        macro("feedbackNone", repairs(rows_of("rq4-feedback/rq4-no_feedback.json"))),
        macro("rawVerified", verified(rows_of("rq4a/raw_llm.json"))),
        macro("selfVerified", verified(rows_of("rq4a/self_refine.json"))),
        macro("fullLlmVerified", verified(rows_of("rq4a/llm.json"))),
        macro("seedsVerified", seeds_verified),
        macro("seedsCount", seeds_n),
        macro("llmVarianceRange", variance_range()),
    ]
    lines += rq4a_rows()
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    text = render()
    if args.check:
        if not OUT.exists() or OUT.read_text() != text:
            print(f"{OUT} is out of date: run scripts/thesis_numbers.py")
            return 1
        print(f"{OUT}: up to date")
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text)
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
