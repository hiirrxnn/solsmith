#!/usr/bin/env python3
"""Thesis-ready tables from the corpus artefacts.

    python scripts/results_table.py                       # both arms, markdown
    python scripts/results_table.py --format latex
    python scripts/results_table.py --write               # update docs/RESULTS.md
    python scripts/results_table.py --check               # fail if the doc has drifted

Reads the committed `rq1-smartbugs-*.json` rather than re-running anything, so the
numbers in the write-up and the numbers in the repository cannot drift apart. Every
figure below is a count from those files; nothing here is typed by hand.

That claim was false when it was written. `docs/RESULTS.md` said its numbers were
generated and they were transcribed: a rerun moved `unchecked_low_level_calls` from 10
verified to 13 and `arithmetic` from 4 to 5, the doc's headline stayed at 44 against a
funnel line of 48 two paragraphs above it, and two whole classes were missing from the
table. Nobody had lied -- the tables were generated once and then the artefacts changed.

So `--write` fills the marked blocks in the doc and `--check` fails when the committed
doc disagrees with the committed artefacts. `tests/test_results_doc.py` runs `--check`,
which turns "remember to regenerate" from a convention into a failing test.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.eval.provenance import rows_of

ARMS = {
    "deterministic": Path("rq1-smartbugs-deterministic.json"),
    "llm": Path("rq1-smartbugs-llm.json"),
}
BUCKETS = [
    ("patcher no-op", "no rule / no change"),
    ("equivalence: actor blind (undecided)",
     "undecided (actor could not exploit the original)"),
    ("equivalence: exploit not closed", "refuted -- patch left the exploit open"),
    ("equivalence: benign divergence", "refuted -- behaviour changed on honest input"),
    ("equivalence: honest caller locked out",
     "refuted -- locked an honest caller out"),
    # The patch does not compile. Counted from the recorded reason text rather than the
    # bucket, because the bucket was wrong for this cause through the whole campaign:
    # `forge build --json` exits 0 on a compile error and reports it inside the JSON, so
    # `ForgeRunner.build` -- which trusted the exit code -- never caught one, and a
    # non-compiling patch fell through to `forge test`, whose error text is not JSON. It
    # was filed as "measurement failed", then as "tests", then as "measurement failed"
    # again, and each of those was read as meaning something it did not. The reason text
    # says `Compiler run failed` / `Error: ...` throughout; see `compile_failures`.
    ("compile", "rejected -- the patched contract does not compile"),
]


def compile_failures(d: dict) -> int:
    """Rounds whose patch did not compile, read from `reject_details`.

    The signal is `forge test produced no parseable output twice (exit 1)`: `forge test
    --json` prints JSON whenever the project compiles, whether its tests pass or fail, so
    text instead of JSON, twice, with forge's ordinary exit 1, is the compiler refusing
    the patch. Across the whole campaign every "measurement failed" round carried exactly
    that -- 10 of 10 for the rule library, 102 of 102 for the model. Matching the compiler's
    own wording instead caught only half, because each detail keeps the tail of the
    output and the tail need not include "Compiler run failed".

    Artefacts produced before `reject_details` existed have no text to read and report 0.
    """
    return sum(1 for r in d.get("rows", []) for x in r.get("reject_details", [])
               if "no parseable output" in x or "does not compile" in x)
# How an arm is named in the write-up, as against the artefact filename it is keyed by.
DISPLAY = {"deterministic": "deterministic", "llm": "LLM"}


def load(path: Path) -> dict | None:
    return json.loads(path.read_text()) if path.exists() else None


def aborted(arms: dict[str, dict | None]) -> list[tuple[str, Path, int]]:
    """Arms whose run stopped early and therefore never measured the whole corpus.

    `run_corpus.py` aborts when the LLM daily quota runs out, rather than grinding
    through the remaining contracts to produce a file of identical errors that reads as a
    failed method. It says so loudly on the console -- "these results are NOT a
    measurement" -- and records `summary.aborted_quota` in the artefact.

    Nothing read it. The artefact states plainly that it is not a measurement, and this
    generator rewrote every table from it without a word: one run lost the last 15 of 143
    contracts to the quota and still produced a corpus-wide `verified` count, a per-class
    breakdown and a cost-per-repair figure. Caught only because the wall-clock column
    looked wrong, which is not a control.

    Returned rather than raised so the caller decides: a partial arm is worth *looking*
    at, it is just not worth publishing.
    """
    out: list[tuple[str, Path, int]] = []
    for name, d in arms.items():
        if not d:
            continue
        # `in_progress` is the same refusal for a different cause. Runs now checkpoint
        # after every contract so an interruption leaves something resumable, and a
        # checkpoint holding 123 rows is otherwise indistinguishable from a finished run
        # over 123 contracts. The flag is cleared only by the final write.
        if not (d.get("summary", {}).get("aborted_quota")
                or d.get("run", {}).get("in_progress")):
            continue
        rows = rows_of(d)
        expected = max((len(rows_of(o)) for o in arms.values()
                        if o and not (o.get("summary", {}).get("aborted_quota")
                                      or o.get("run", {}).get("in_progress"))),
                       default=len(rows))
        out.append((name, ARMS[name], max(expected - len(rows), 0)))
    return out


def assembled(arms: dict[str, dict | None]) -> list[tuple[str, str, str]]:
    """Arms whose rows were measured by more than one version of the pipeline.

    `run_corpus.py --resume` refuses by default when the artefact's `pipeline_digest`
    differs from the tree, and `--resume-across-pipelines` overrides that while recording
    both digests and `spans_pipeline_states`. The override is legitimate -- an arm needing
    two days of quota cannot avoid a digest change forever -- but the resulting column is
    a different kind of object from one measured in a single sitting, and a reader of the
    tables is entitled to know.

    Reported, never refused: the operator asserted the diff could not change a row, and
    this cannot re-check that. What it can do is stop the assertion from being invisible.
    Recording a fact and then reading it nowhere is the defect this repository keeps
    finding, and this one was committed here two days ago.
    """
    out: list[tuple[str, str, str]] = []
    for name, d in arms.items():
        run = (d or {}).get("run") or {}
        if not run.get("spans_pipeline_states"):
            continue
        prior = run.get("resumed_from") or {}
        # `resumed_from` holds only the *immediately* preceding artefact, so a second
        # resume overwrites the digest of the first and the pair collapses to
        # "x -> x" -- a note that announces a span and then shows none. `chain` carries
        # every state that contributed rows, when the artefact has one.
        chain = [str(c) for c in (prior.get("pipeline_digest_chain") or [])]
        if len(chain) >= 2:
            out.append((name, " -> ".join(chain[:-1]), chain[-1]))
        else:
            out.append((name, str(prior.get("pipeline_digest")),
                        str(run.get("pipeline_digest"))))
    return out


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


def per_class_repairs(d: dict) -> dict[str, tuple[int, int, int, int]]:
    """(contracts, planned, repaired, optimised only) per class.

    `verified` counts a contract with any accepted round, and since gas-only rounds can be
    accepted it no longer means "repaired": five SmartBugs contracts verify on a
    `constant` alone and close no exploit -- BlackJack was the whole of bad randomness's
    12%. A repair is a contract with at least one round whose exploit was demonstrated on
    the original and closed by the patch.
    """
    out: dict[str, list[int]] = {}
    for r in d["rows"]:
        e = out.setdefault(r["label"] or "(unlabelled)", [0, 0, 0, 0])
        e[0] += 1
        e[1] += 1 if r["rounds"] else 0
        if r["accepted"]:
            e[2 if r.get("exploits_closed", 0) else 3] += 1
    return {k: tuple(v) for k, v in out.items()}


def facts(arms: dict[str, dict | None]) -> dict:
    """The handful of figures the prose quotes, derived rather than typed.

    Every one of these appeared in `docs/RESULTS.md` as a hand-written number and every
    one of them was stale.
    """
    det, llm = arms.get("deterministic"), arms.get("llm")
    out: dict[str, object] = {}
    if det:
        d = arm_stats(det)
        out["det_verified"] = d["verified"]
        out["det_noop"] = d["no_op"]
        out["det_attempts"] = d["attempts"]
        out["det_survival"] = d["survival"]
        out["det_benign_divergence"] = d["buckets"]["equivalence: benign divergence"]
        out["funnel"] = det["summary"]["funnel"]
    if llm:
        l = arm_stats(llm)
        out["llm_verified"] = l["verified"]
        out["llm_noop"] = l["no_op"]
        out["llm_attempts"] = l["attempts"]
        out["llm_survival"] = l["survival"]
        out["llm_benign_divergence"] = l["buckets"]["equivalence: benign divergence"]
    if det and llm:
        out["attempt_ratio"] = out["llm_attempts"] / max(out["det_attempts"], 1)
        out["verified_shortfall"] = 1 - out["llm_verified"] / max(out["det_verified"], 1)
        out["llm_unfaithful_share"] = (out["llm_benign_divergence"]
                                       / max(out["llm_attempts"], 1))
    return out


# Rejections that a detector-based verifier would not have made. Equivalence is checked
# *after* the compile, the author's tests and the Slither delta, so a round rejected on
# equivalence grounds had already passed everything prior work checks -- which makes it a
# patch such a system ships. The two halves are kept apart because they mean different
# things: `benign divergence` is caught by the universal half of CONDITIONAL equivalence,
# which prior work could in principle check, and `exploit not closed` only by the
# existential half, which none of them asserts.
REFUTED = {"equivalence: exploit not closed": "vacuous",
           "equivalence: benign divergence": "benign divergence",
           # Caught by the universal half too, but only since 2026-09-28: before the
           # lock-out probe, the narrowing relation accepted a patch that refused every
           # ordinary caller. Its own column so that change stays visible.
           "equivalence: honest caller locked out": "lock-out"}
UNDECIDED = ("equivalence: actor blind (undecided)", "equivalence: inconclusive")


def blindness(d: dict) -> dict:
    """What a detector-only verifier would have shipped from this arm's rounds.

    Sound per round: each such round had passed everything a detector-based verifier
    checks at the moment it was judged. It is not an exact count of what a real
    `no_outer_loop` run ships, because once that arm ships a patch its later rounds judge
    different code: on the final pipeline the full system refuted 15 rounds on the
    reentrancy class against the arm's 14 shipped (`rq4/rq4-table.md`, and RQ3 in
    docs/RESULTS.md). One caveat, stated because it is not zero: for a *pure
    optimization* round the gas gate runs after equivalence, so such a round might have
    been rejected for no gas improvement instead of shipped. That makes this an upper
    bound on STRICT rounds and exact on CONDITIONAL ones, and this corpus is almost
    entirely the latter.
    """
    c = Counter(x for r in d["rows"] for x in r["reject_reasons"])
    refuted = {label: c[key] for key, label in REFUTED.items()}
    undecided = sum(c[k] for k in UNDECIDED)
    verified = sum(r["accepted"] for r in d["rows"])
    shipped = verified + sum(refuted.values()) + undecided
    return {"verified": verified, **refuted, "undecided": undecided,
            "refuted": sum(refuted.values()), "shipped": shipped,
            "share": sum(refuted.values()) / shipped if shipped else 0.0}


ATTACKERS = Path("attackers.json")
# The order RQ2b reports them in: largest class first, then by reach.
_REACH_CLASSES = ("access_control", "unchecked_low_level_calls", "reentrancy",
                  "bad_randomness", "time_manipulation")


def reach_table() -> str | None:
    """Per-class adversarial reach, counted from `attackers.json`.

    Generated because the hand-written version had drifted from its own artefact *and*
    from its own prose: two rows carried improved figures annotated "(was 35%)" and
    "(was 34%)" -- which are the artefact's values -- while the paragraph below still read
    "31 exploits demonstrated". The table summed to 41.

    `reach` is over *decided* contracts, not over the class: a harness that would not
    compile says nothing about whether the actor can exploit the bug, and folding those
    into the denominator would report a synthesis limit as an actor limit.
    """
    if not ATTACKERS.exists():
        return None
    rows = rows_of(json.loads(ATTACKERS.read_text()))
    by: dict[str, Counter] = {}
    for r in rows:
        by.setdefault(r["class"], Counter())[r["verdict"]] += 1

    out = ["| class | n | fires | blind | undecided | reach (of decided) |",
           "|---|---:|---:|---:|---:|---:|"]
    tot_fires = tot_decided = 0
    for cls in [c for c in _REACH_CLASSES if c in by] + [
            c for c in sorted(by) if c not in _REACH_CLASSES]:
        c = by[cls]
        n = sum(c.values())
        fires, blind = c["actor_fires"], c["actor_blind"]
        decided = fires + blind
        tot_fires += fires
        tot_decided += decided
        pct = f"{fires / decided:.0%}" if decided else "n/a"
        out.append(f"| `{cls}` | {n} | **{fires}** | {blind} | {n - decided} | {pct} |")
    out.append(f"\n**{tot_fires} exploits demonstrated, {tot_decided} of {len(rows)} "
               f"contracts decided.**")
    return "\n".join(out)


def verified_sets(arms: dict[str, dict | None]) -> dict:
    """Which contracts each arm verified, and how the two sets overlap.

    Quoted in three places and hand-counted in all of them: both documents said "7 only
    the rule library" against artefacts that say 11, which the totals contradict on their
    own -- 48 verified is 37 shared plus 11, not plus 7. Generated instead.
    """
    det, llm = arms.get("deterministic"), arms.get("llm")
    if not (det and llm):
        return {}
    # Keyed by path, not file name: SmartBugs files the same contract under two classes
    # (`0x627fa62c...sol` is both reentrancy and unchecked calls), and once both copies
    # verified, keying by name merged them and the partition stopped adding up.
    def names(d):
        return {r["path"] for r in d["rows"] if r["accepted"]}
    a, b = names(det), names(llm)
    return {"common": len(a & b), "only_rules": len(a - b), "only_model": len(b - a),
            "only_model_names": sorted(Path(p).name for p in b - a)}


def cost(d: dict) -> dict:
    """RQ6 in full: rounds to convergence, elapsed time, tokens and money per contract.

    Tokens used to be absent here, and the reason recorded in this docstring was that
    `run_corpus` did not carry them out of `OptimiseReport`. That gap was closed and this
    comment was not, so the table went on omitting a column the artefacts had been
    carrying for a while -- the same defect as the tables it generates, one level up.

    `usd` is `None`, not zero, when any contract in the arm has an unpriced cost. A single
    unknown makes the total unknown rather than smaller, which is the distinction
    `eval/cost.py` exists to preserve and the one a `sum(... or 0)` would quietly destroy.
    The deterministic arm is genuinely free -- no model, no tokens -- and reports 0.

    `seconds` is elapsed time inside a worker, not CPU time: for the LLM arm most of it is
    spent waiting on the API, which is why its median and mean are an order of magnitude
    apart. The median is the typical contract and the mean carries the tail; both are
    reported because for a cost question the tail is the bill.
    """
    rows = d["rows"]
    reached = [r for r in rows if r["rounds"]] or rows
    secs = [r["seconds"] for r in rows]
    # Per closed exploit, not per accepted round: a gas-only round is accepted and repairs
    # nothing, and dividing by it made a repair look cheaper than it was.
    verified = sum(r.get("exploits_closed", 0) for r in rows)
    prompt = sum(r.get("prompt_tokens") or 0 for r in rows)
    completion = sum(r.get("completion_tokens") or 0 for r in rows)
    costs = [r.get("usd_cost") for r in rows if r["rounds"]]
    usd = None if any(c is None for c in costs) else sum(costs)
    return {
        "n": len(rows),
        "median_rounds": statistics.median(r["rounds"] for r in reached),
        "median_s": statistics.median(secs),
        "mean_s": statistics.mean(secs),
        "total_h": sum(secs) / 3600,
        "s_per_repair": sum(secs) / verified if verified else None,
        "tokens": prompt + completion,
        "tokens_per_repair": (prompt + completion) / verified if verified else None,
        "usd": usd,
        "usd_per_repair": (usd / verified) if (usd is not None and verified) else None,
    }


BEGIN = "<!-- BEGIN GENERATED: {} -->"
END = "<!-- END GENERATED: {} -->"


def splice(doc: str, block: str, body: str, where: Path | str = "docs/RESULTS.md") -> str:
    """Replace one marked block, refusing to guess if the markers are not there.

    A silent no-op here would leave the doc stale while the check passed, which is the
    failure this whole mechanism exists to prevent.
    """
    b, e = BEGIN.format(block), END.format(block)
    if b not in doc or e not in doc:
        raise SystemExit(f"{where} has no {block!r} block "
                         f"(expected {b} ... {e})")
    head, rest = doc.split(b, 1)
    _, tail = rest.split(e, 1)
    return f"{head}{b}\n{body.strip()}\n{e}{tail}"


# Run parameters that change *what* is measured, so two arms must agree on them to be
# compared. Kept beside the check rather than inside it so a new parameter is one edit.
COMPARABLE_PARAMETERS = ("corpus", "limit", "timeout", "ablation")


def provenance_warning(arms: dict[str, dict | None]) -> str:
    """A banner when the arms being compared did not come from the same pipeline.

    Every table below that names two arms in one row is a comparison, and a comparison
    needs identical code on both sides. Re-running one arm and not the other is the
    ordinary way to break that -- it happened here on 2026-09-10, when three targeting
    fixes took the deterministic arm from 48 verified to 60 while the LLM arm, which
    costs API quota to reproduce, still held numbers from before them. Read together, the
    rule library appeared to have gained on the model by 13 contracts it had not gained.

    A note in the prose would have gone stale the moment the arms matched again. This
    reads the `git_commit` each artefact records and says so or stays silent, so the
    warning cannot outlive the condition. An artefact written before provenance existed
    has no commit at all, which is itself worth flagging: unknown is not the same as
    matching.
    """
    seen: dict[str, tuple[str, str]] = {}
    for name, payload in arms.items():
        if not isinstance(payload, dict):
            continue
        run = payload.get("run") or {}
        # The digest, not the commit. A commit that touched only docs, tests or a
        # reporting script leaves the pipeline identical, and flagging arms that agree
        # teaches a reader to ignore the banner that matters. `pipeline_digest` hashes
        # exactly what a worker re-imports.
        seen[name] = (run.get("pipeline_digest", "") or "unknown",
                      run.get("git_commit", "") or "unknown")
    code_differs = len({d for d, _ in seen.values()}) > 1

    # The digest covers code and nothing else. Two arms at the same digest can still have
    # been measured differently: a contract cut off at a 300s limit in one arm runs to
    # completion at 900s in the other, and on this corpus that moved five contracts and
    # 127 rounds. `patcher` is excluded because it is the variable the comparison exists to
    # vary; `jobs` because it changes speed, not what is measured.
    params: dict[str, dict[str, str]] = {}
    for name, payload in arms.items():
        if not isinstance(payload, dict):
            continue
        run = payload.get("run") or {}
        params[name] = {k: str(run.get(k, "unknown"))
                        for k in COMPARABLE_PARAMETERS}
    differing = sorted(k for k in COMPARABLE_PARAMETERS
                       if len({p[k] for p in params.values()}) > 1)

    if not code_differs and not differing:
        return ""
    parts: list[str] = []
    if code_differs:
        detail = ", ".join(f"`{a}` at {c} (pipeline {d})"
                           for a, (d, c) in sorted(seen.items()))
        parts.append("> **These arms were measured on different revisions** — " + detail
                     + ".")
    if differing:
        detail = "; ".join(
            f"`{k}` " + ", ".join(f"{a}={params[a][k]}" for a in sorted(params))
            for k in differing)
        parts.append("> **These arms were measured with different settings** — " + detail
                     + ".")
    return "\n".join(parts) + (
        " Rows that put two arms side by side are comparisons, and a comparison needs the "
        "same code and the same settings on both sides; treat the cross-arm figures as "
        "provisional until every arm is re-run to match. This banner disappears on its "
        "own when they do.\n")


def actor_gap(det: dict | None, reach_rows: list[dict] | None) -> str:
    """What the pipeline actually loses to actor blindness, as opposed to what it looks like.

    `validate_attackers.py` reaches most of the corpus in isolation while the pipeline
    still records many rounds undecided for want of an exploitable original, and
    docs/EXPERIMENTS.md names that gap as the interesting quantity: "whatever separates
    those two is what the pipeline loses". The two are measured differently -- the script
    hand-builds a finding and targets the largest contract in the file, the pipeline passes
    Slither's findings and targets the contract under repair -- so a raw difference of
    counts answers nothing.

    This intersects them per contract instead. The load-bearing number is the last one: a
    contract the pipeline verified while the validator says no actor can exploit it would
    mean the CONDITIONAL obligation was discharged against an actor that cannot act, which
    is the one way this could be unsound rather than merely pessimistic.

    That row is split, because "verified" stopped meaning "repaired": a contract verified
    on a gas rewrite alone makes no existential claim, so the validator's verdict on it is
    beside the point. Pinned at zero for two evaluations, the unsplit row read 3 and then 6
    while the prose beside it still said zero -- and four of the six were gas-only. The
    other two were repaired by an actor the validator did not try: it built one finding
    from the file's class label, and `lotto.sol` (filed as unchecked calls) fell to the
    access-control actor, `arbitrary_location_write_simple.sol` (access control) to the
    underflow one. The validator now also runs every actor the pipeline has and records
    that as `any_actor`, and the soundness row is counted against it.
    """
    if not det or not reach_rows:
        return ""
    reach = {Path(r["path"]).name: r for r in reach_rows}
    rows = {Path(r["path"]).name: r for r in rows_of(det)}
    fires = {k for k, r in reach.items() if r.get("verdict") == "actor_fires"}
    blind = {k for k, r in reach.items() if r.get("verdict") == "actor_blind"}
    # Blind to every actor the pipeline has, not only the class's (`validate_attackers`
    # records both); an artefact from before the field falls back to the class verdict.
    none = {k for k, r in reach.items()
            if r.get("any_actor", r.get("verdict")) == "actor_blind"}
    und = {k for k, r in rows.items()
           if any("actor blind" in x for x in (r.get("reject_reasons") or []))}
    ver = {k for k, r in rows.items() if r["stage"] == "verified"}
    fixed = {k for k, r in rows.items() if r.get("exploits_closed")}
    both = und & fires
    return (
        f"| contracts with a blind round *and* a firing standalone actor | {len(both)} |\n"
        f"| of those, verified anyway — the blind rounds cost nothing | {len(both & ver)} |\n"
        f"| of those, not verified | {len(both - ver)} |\n"
        f"| verified while the class's actor is blind to them | {len(ver & blind)} |\n"
        f"| of those, on a gas rewrite alone — no exploit claimed | "
        f"{len((ver & blind) - fixed)} |\n"
        f"| of those, repaired — by an actor of another class | "
        f"{len((ver & blind & fixed) - none)} |\n"
        f"| **repaired while no actor can exploit them** | **{len(fixed & none)}** |"
    )


def timeout_note(det: dict) -> str:
    """How much of `compiled -> planned` was a wall-clock limit rather than a decision.

    The funnel alone attributes every stage drop to the pipeline. A contract cut off at
    `--timeout` never reaches retrieval and is recorded at the stage it had got to, which
    is one this project owns -- so wall-clock casualties read as planning failures with
    nothing anywhere saying otherwise. That is the attribution defect already fixed for
    contracts Slither cannot parse, which were moved out of `compiled` for this reason.

    It matters more than a footnote suggests: on this corpus six contracts are cut off,
    and two more sit within 25% of the limit, so which side of it they land on depends on
    machine load. One of them (`rubixi.sol`, 253s against a 300s limit) flipped a re-run
    from 63 verified to 62.

    Generated rather than written, because the count moves with the corpus and the limit.
    """
    f = det["summary"]["funnel"]
    timeouts = sum(1 for r in rows_of(det) if "timeout" in (r.get("error") or ""))
    if not timeouts:
        return ""
    limit = (det.get("run") or {}).get("timeout") or 0
    return (f"\n\n{timeouts} of the {f['compiled'] - f['planned']} contracts that "
            f"compiled but never reached a plan were stopped by the {limit:.0f}s "
            f"per-contract wall-clock limit rather than by anything the pipeline decided.")


def render_blocks(arms: dict[str, dict | None]) -> dict[str, str]:
    """The doc's generated blocks, keyed by marker name."""
    det = arms.get("deterministic")
    out: dict[str, str] = {name: imported_block(name) for name in IMPORTED}
    out["seeds"] = seed_sensitivity_block()
    out["llm_variance"] = llm_variance_block()
    out["rq2_corpus"] = rq2_corpus_block()
    out["gas"] = gas_block(arms)
    warning = provenance_warning(arms)

    def prefixed(body: str) -> str:
        """Prepend the mismatch banner to a block that compares arms."""
        return f"{warning}\n{body}" if warning else body
    reach = reach_table()
    if reach:
        out["reach"] = reach
    reach_rows = (rows_of(json.loads(ATTACKERS.read_text()))
                  if ATTACKERS.exists() else None)
    gap = actor_gap(det, reach_rows)
    if gap:
        out["actor_gap"] = ("| | contracts |\n|---|---:|\n" + gap)
    if det:
        f = det["summary"]["funnel"]
        by = per_class_repairs(det)
        repaired = sum(v[2] for v in by.values())
        optimised = sum(v[3] for v in by.values())
        out["funnel"] = ("```\n" + " -> ".join(f"{k} {v}" for k, v in f.items())
                         + "\n```\n\nOf the " + str(f.get("verified", 0)) + " verified, **"
                         + str(repaired) + " are repairs** -- an exploit demonstrated on the "
                         "original and closed by the patch -- and " + str(optimised)
                         + " verified on a gas optimisation alone." + timeout_note(det))
        rows = ["| class | n | planned | repaired | rate | optimised only |",
                "|---|---:|---:|---:|---:|---:|"]
        for cls, (n, planned, rep, opt) in sorted(
                by.items(), key=lambda kv: (-kv[1][2], kv[0])):
            rate = f"**{rep / max(n, 1):.0%}**" if rep else f"{rep / max(n, 1):.0%}"
            rows.append(f"| `{cls}` | {n} | {planned} | {rep} | {rate} | {opt} |")
        out["per_class"] = "\n".join(rows)

    live = {k: v for k, v in arms.items() if v}
    if live:
        header = ("| arm | patches a detector-only verifier ships | of those, refuted "
                  "| vacuous | benign divergence | lock-out |")
        rows = [header, "|---|---:|---:|---:|---:|---:|"]
        for name, d in live.items():
            b = blindness(d)
            rows.append(f"| {DISPLAY.get(name, name)} | {b['shipped']} "
                        f"| **{b['refuted']}** ({b['share']:.0%}) | {b['vacuous']} "
                        f"| {b['benign divergence']} | {b['lock-out']} |")
        out["blindness"] = prefixed("\n".join(rows))

        header = ("| arm | rounds (median) | s/contract median | mean | elapsed "
                  "| s per repair | tokens | tokens per repair | USD | USD per repair |")
        rows = [header, "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for name, d in live.items():
            c = cost(d)
            per = "n/a" if c["s_per_repair"] is None else f"**{c['s_per_repair']:.0f}**"
            # `None` is "not measured" and 0 is "measured, and free"; the deterministic
            # arm really is the second. Printing "$0.00" for the first is the defect that
            # made `eval/cost.py` return None in the first place.
            usd = "n/a" if c["usd"] is None else f"${c['usd']:.4f}"
            usd_per = ("n/a" if c["usd_per_repair"] is None
                       else f"**${c['usd_per_repair']:.4f}**")
            tok_per = ("n/a" if c["tokens_per_repair"] is None
                       else f"{c['tokens_per_repair']:,.0f}")
            rows.append(f"| {DISPLAY.get(name, name)} | {c['median_rounds']:.0f} "
                        f"| {c['median_s']:.0f} | {c['mean_s']:.0f} "
                        f"| {c['total_h']:.1f} h | {per} | {c['tokens']:,} "
                        f"| {tok_per} | {usd} | {usd_per} |")
        out["cost"] = prefixed("\n".join(rows))

        v = verified_sets(arms)
        if v:
            # Address-named contracts are truncated the way the prose does it: a 40-hex
            # filename is unreadable inline and identifies nothing a reader can hold on
            # to, while the first eight digits match how they are cited elsewhere.
            def _short(n: str) -> str:
                stem = n.removesuffix(".sol")
                return stem[:10] if stem.startswith("0x") and len(stem) > 12 else stem

            names = ", ".join(f"`{_short(n)}`" for n in v["only_model_names"])
            out["overlap"] = prefixed(
                f"Verified sets: **{v['common']} in common**, {v['only_rules']} only the "
                f"rule library, {v['only_model']} only the model"
                + (f" ({names})." if names else "."))

        stats = {n: arm_stats(d) for n, d in live.items()}
        # Bold the leader in each column, the usual convention -- and note it lands on
        # the *rule library* here, which is the finding rather than an accident of
        # formatting.
        best_ver = max(s["verified"] for s in stats.values())
        best_surv = max(s["survival"] for s in stats.values())
        rows = ["| arm | attempts | no-op | verified | survival | exploits closed |",
                "|---|---:|---:|---:|---:|---:|"]
        for name, st in stats.items():
            ver = (f"**{st['verified']}**" if st["verified"] == best_ver
                   else str(st["verified"]))
            surv = (f"**{st['survival']:.1%}**" if st["survival"] == best_surv
                    else f"{st['survival']:.1%}")
            rows.append(f"| {DISPLAY.get(name, name)} | {st['attempts']} | "
                        f"{st['no_op']} | {ver} | {surv} | {st['closed']} |")
        out["arms"] = "\n".join(rows)

        rows = ["| why a round was rejected | "
                + " | ".join(DISPLAY.get(n, n) for n in live) + " |",
                "|---|" + "---:|" * len(live)]
        for key, label in BUCKETS:
            cells = " | ".join(str(compile_failures(d) if key == "compile"
                                   else arm_stats(d)["buckets"][key]) for d in live.values())
            rows.append(f"| {label} | {cells} |")
        out["rejections"] = "\n".join(rows)
    return out


# Which blocks each document owns. Explicit rather than "splice whatever markers you
# find", so a renamed or misspelled marker fails instead of quietly generating nothing --
# a doc whose markers no longer match would otherwise pass `--check` while stale, which
# is the exact failure this mechanism exists to prevent.
# Tables produced by another script, spliced in rather than recomputed. Each owns its
# own question and its own artefact; duplicating the rendering here is how two versions
# of one number come to exist.
IMPORTED = {
    "rq4a": (Path("rq4a/rq4a-table.md"),
             ("scripts/reproduce.py --only rq4a-llm,rq4a-raw_llm,rq4a-self_refine && "
              "scripts/rq4a_table.py --dir rq4a --out rq4a/rq4a-table.md")),
    "rq4": (Path("rq4/rq4-table.md"),
            "scripts/run_ablation.py --corpus corpus/smartbugs/reentrancy"),
    # A separate sweep by necessity, not by choice: `no_feedback` is the one arm that
    # needs a live graph and two passes, and forcing --jobs 1 for it would have made the
    # other six take four times as long for no reason. Kept in its own directory so the
    # two cannot be confused for arms of one run.
    "rq4_feedback": (Path("rq4-feedback/rq4-table.md"),
                     ("scripts/run_ablation.py --corpus corpus/smartbugs/reentrancy "
                      "--arms full,no_feedback --graph --passes 2 --blacklist-n 3 "
                      "--timeout 2700 --out-dir rq4-feedback")),
    # `--patcher deterministic` is not optional: `run_pipeline.py` defaults to the LLM,
    # and RQ5 was measured with the rule library -- rq5-table.md says so -- so this hint
    # without it regenerated the table under a different patcher.
    "rq4_feedback_requires": (Path("rq4-feedback-requires/rq4-table.md"),
                              ("scripts/run_ablation.py --corpus "
                               "corpus/smartbugs/reentrancy --arms full,no_feedback "
                               "--graph --passes 2 --blacklist-n 3 --failure-key requires "
                               "--timeout 2700 --out-dir rq4-feedback-requires")),
    "rq5": (Path("rq5-table.md"),
            ("scripts/run_pipeline.py --bench ./bench --pareto --patcher deterministic "
             "--out rq5-pareto.json && "
             "scripts/pareto_table.py --out rq5-table.md")),
}


SEED_DIR = Path("seed-sensitivity")


VARIANCE_DIR = Path("llm-variance")


def llm_variance_block() -> str:
    """The full LLM arm on the reentrancy class, run four times on identical code.

    Temperature 0 does not make the provider deterministic, and each different patch
    changes what the next round plans, so the arm's result is a distribution. The rows are
    `rq4a/llm.json` and its repeats; the line under them says how wide the distribution is
    and how many repairs are stable -- verified in every run -- against merely possible.
    """
    files = [p for p in [Path("rq4a/llm.json"), *sorted(VARIANCE_DIR.glob("llm-rep*.json"))]
             if p.exists()]
    runs = [(p, load(p)) for p in files]
    runs = [(p, d) for p, d in runs if d]
    if len(runs) < 2:
        return ("*Not yet run.* Produce it with:\n\n```bash\nscripts/reproduce.py --only "
                "llm-rep1,llm-rep2,llm-rep3\n```")
    rows = ["| run | repaired | verified rounds | refuted | undecided | no-op | tokens |",
            "|---|---:|---:|---:|---:|---:|---:|"]
    sets, repaired = [], []
    for p, d in runs:
        b, st = blindness(d), arm_stats(d)
        rep = {r["path"] for r in d["rows"] if r.get("exploits_closed", 0)}
        sets.append(rep)
        repaired.append(len(rep))
        tokens = sum((r.get("prompt_tokens") or 0) + (r.get("completion_tokens") or 0)
                     for r in d["rows"])
        rows.append(f"| `{p}` | {len(rep)} | {b['verified']} | {b['refuted']} | "
                    f"{b['undecided']} | {st['no_op']} | {tokens:,} |")
    always, ever = set.intersection(*sets), set.union(*sets)
    rows.append("")
    rows.append(f"Across {len(runs)} runs the arm repairs **{min(repaired)}–{max(repaired)}** "
                f"contracts; **{len(always)}** are repaired in every run and {len(ever)} in "
                f"at least one.")
    return "\n".join(rows)


def seed_sensitivity_block() -> str:
    """The reentrancy class under five fuzz seeds, one row per seed.

    Every artefact uses one fixed seed (`VerifyConfig.fuzz_seed`, 0x2a), which is what
    made the refutation split reproducible: two seeded runs matched on every field of all
    31 rows, where unseeded runs of identical code disagreed. The price is that each
    result is one sample of the fuzzer, and "is 0x2a a lucky seed?" is the first question
    that invites. This answers it by measurement. The seed shown is read from each
    artefact's recorded config, not from its filename.
    """
    files = sorted(SEED_DIR.glob("seed-*.json"))
    if not files:
        return ("*Not yet run.* Produce it with:\n\n```bash\n"
                "scripts/reproduce.py --only " + ",".join(
                    f"seed-{s}" for s in ("0x2a", "0x1", "0x2", "0x3", "0x4"))
                + "\n```")
    header = ("| fuzz seed | verified | refuted: exploit left open | "
              "refuted: honest behaviour changed | undecided |")
    rows = [header, "|---|---:|---:|---:|---:|"]
    verified, refuted = [], []
    for f in files:
        d = load(f)
        if not d:
            continue
        seed = ((d.get("run") or {}).get("config") or {}).get("verify", {}).get(
            "fuzz_seed", "?")
        b = blindness(d)
        verified.append(b["verified"])
        refuted.append(b["refuted"])
        rows.append(f"| `{seed}` | {b['verified']} | {b['vacuous']} | "
                    f"{b['benign divergence']} | {b['undecided']} |")
    if len(verified) > 1:
        rows.append("")
        rows.append(f"Across {len(verified)} seeds `verified` ranges "
                    f"**{min(verified)}–{max(verified)}** and refutations "
                    f"**{min(refuted)}–{max(refuted)}**.")
    return "\n".join(rows)


# A probe whose patched run moved by more than half the 30M block limit (scaffold.py) hit
# the ceiling: one fuzzed input ran out of gas, and the delta measures the limit, not the
# patch. Three LLM repairs of `airdrop.transfer(..., address[] _tos, ...)` read +29.3M on
# 2026-10-14 for that reason. Counted apart, never summed.
EXHAUSTED_GAS = 15_000_000


def gas_block(arms: dict[str, dict | None]) -> str:
    """Runtime gas on the benchmark, over each arm's verified contracts.

    Savings and costs are counted and summarised apart, by median, because they come
    from different places -- a constant inlined saves an SLOAD, a mutex costs two SSTOREs
    -- and a single total would let one cancel the other into a number that describes
    neither.
    """
    head = [("| arm | verified | runtime saved | median saving | runtime cost | median cost "
             "| unchanged | exhausted |"),
            "|---|---:|---:|---:|---:|---:|---:|---:|"]
    rows = []
    for name, d in arms.items():
        if not d:
            continue
        ver = [r for r in d["rows"] if r["stage"] == "verified"]
        deltas = [r.get("runtime_delta") or 0 for r in ver]
        exhausted = [x for x in deltas if abs(x) > EXHAUSTED_GAS]
        kept = [x for x in deltas if abs(x) <= EXHAUSTED_GAS]
        saved = sorted(x for x in kept if x < 0)
        spent = sorted(x for x in kept if x > 0)
        med = lambda xs: f"{statistics.median(xs):+,.0f}" if xs else "–"
        rows.append(f"| {DISPLAY.get(name, name)} | {len(ver)} | {len(saved)} | {med(saved)} "
                    f"| {len(spent)} | {med(spent)} | {kept.count(0)} | {len(exhausted)} |")
    return "\n".join(head + rows) if rows else "*No corpus arm to report.*"


RQ2_CORPUS = Path("rq2-corpus.json")


def _rq2_outcome(f: dict) -> str:
    """One judged function: upheld, a refutation by kind, undecided, or unjudged."""
    v = f.get("verdict")
    if v != "refuted":
        return v or "unjudged"
    s = f.get("summary", "")
    if "locked_out=True" in s:
        return "lock-out"
    if "benign_equiv=False" in s:
        return "benign divergence"
    return "vacuous"


def rq2_corpus_block() -> str:
    """RQ2 on the benchmark: each arm's changed functions as the oracle judged them."""
    if not RQ2_CORPUS.exists():
        return ("*Not yet run.* This section is generated from `rq2-corpus.json`, which "
                "does not exist in this checkout. Produce it with:\n\n```bash\n"
                ".venv/bin/python scripts/run_rq2_corpus.py --jobs 4 --out rq2-corpus.json"
                "\n```")
    d = json.loads(RQ2_CORPUS.read_text())
    rows = d["rows"]
    arms = d["run"].get("arms") or ["joint", "gas_first", "vuln_first"]
    kinds = ["upheld", "vacuous", "benign divergence", "lock-out", "undecided",
             "does not compile"]
    lines = [(f"{sum(bool(r['opportunity']) for r in rows)} of {len(rows)} contracts have a "
              f"function where the arms can differ "
              f"({sum(len(r['opportunity']) for r in rows)} functions); the arms run there."),
             "",
             "| arm | contracts changed | functions judged | " + " | ".join(kinds)
             + " | contracts broken |",
             "|---|---:|---:|" + "---:|" * len(kinds) + "---:|"]
    for arm in arms:
        outs = [_rq2_outcome(f) for r in rows for f in r["arms"].get(arm, {})
                .get("functions", {}).values()]
        changed = sum(bool(r["arms"].get(arm, {}).get("applied")) for r in rows)
        broken = sum(bool(r["arms"].get(arm, {}).get("broken")) for r in rows)
        lines.append(f"| `{arm}` | {changed} | {len(outs)} | "
                     + " | ".join(str(outs.count(k)) for k in kinds) + f" | {broken} |")
    # Where the arms disagree on the same function is the evidence; totals can tie
    # while the arms fail on different functions.
    diff = []
    for r in rows:
        fns = sorted({k for a in arms for k in r["arms"].get(a, {}).get("functions", {})})
        for fn in fns:
            got = {a: _rq2_outcome(r["arms"][a]["functions"][fn])
                   if fn in r["arms"].get(a, {}).get("functions", {}) else "unchanged"
                   for a in arms}
            if len(set(got.values())) > 1:
                diff.append(f"| `{fn}` | " + " | ".join(got[a] for a in arms) + " |")
    if diff:
        lines += ["", "Functions where the arms disagree:", "",
                  "| function | " + " | ".join(f"`{a}`" for a in arms) + " |",
                  "|---|" + "---|" * len(arms)] + diff
    else:
        lines += ["", "No function where the arms disagree."]
    return "\n".join(lines)


def imported_block(name: str) -> str:
    """The other script's table, or a line saying it has not been run.

    "Not yet run" is a real state and it must look different from "run, and found
    nothing". A blank section reads as the second.
    """
    path, how = IMPORTED[name]
    if path.exists():
        body = path.read_text().strip()
        # Strip the imported file's own top-level heading: the chapter supplies one, and
        # two `##` lines for the same section render as two sections in the table of
        # contents. The file is also read on its own, where the heading is wanted, so it
        # is dropped here rather than removed there.
        return re.sub(r"\A##[^\n]*\n+", "", body)
    return (f"*Not yet run.* This section is generated from `{path}`, which does not "
            f"exist in this checkout. Produce it with:\n\n```bash\n{how}\n```")


DOCS: dict[Path, tuple[str, ...]] = {
    Path("docs/RESULTS.md"): ("funnel", "per_class", "gas", "arms", "llm_variance",
                              "rejections",
                              "rq2_corpus",
                              "blindness",
                              "cost", "overlap", "rq4a", "rq4", "rq4_feedback",
                              "rq4_feedback_requires", "rq5", "seeds"),
    # EXPERIMENTS.md is a lab notebook and most of its tables are history that should
    # stay as it was recorded. Only the section that calls itself the *current* result is
    # generated; its headline said 41 verified against an artefact reading 48.
    Path("docs/EXPERIMENTS.md"): ("funnel", "per_class", "overlap", "reach", "actor_gap",
                                 "arms",
                                  "rejections"),
    # The most-read file, and the one that had drifted furthest: it quoted reentrancy at
    # 65% against an artefact reading 71%, no-ops at 221 against 199, and "10 to 44"
    # against a funnel of 48 four lines above.
    Path("README.md"): ("funnel", "per_class"),
    # No generated blocks, and listed anyway: the prose check iterates this mapping, and
    # DEMO.md is the document read out loud in front of an examiner. It was carrying "Of
    # 187 patches a real LLM produced, 51 changed observable behaviour" against an
    # artefact reading 201 and 66 -- the worst possible place for a stale number and the
    # only doc nothing was watching.
    Path("docs/DEMO.md"): (),
}


# Every committed artefact a table is drawn from, and the command that regenerates it.
# Every committed artefact, as a glob, with the command that regenerates it.
#
# This used to name three files. The staleness check therefore printed "all committed
# artefacts match the current pipeline" while the sources behind the RQ2, RQ4 and RQ5
# tables were not stamped at all -- thirteen files the check was never asked about, the
# oldest predating provenance stamping entirely. `test_every_committed_artefact_is_
# accounted_for` now fails if a JSON artefact is committed that matches no entry here and
# is not listed in `HISTORICAL_ARTEFACTS`: an artefact the guard does not know about is
# one it is silently exempting, which the doc-marker tests already call worse than none.
#
# Timeouts are `reproduce.LIMIT` throughout. `verified` is only stable away from the
# per-contract limit, and a table whose arms ran under different limits compares the
# limits. It was 900s until single-threaded fuzzing (for determinism) lengthened the
# heaviest contracts' campaigns: `smart_billions.sol`, already at 850s, and
# `dos_number.sol` (590s -> over 900s) were cut off, with the verified set unchanged but
# their rounds gone from every rejection count -- the limit deciding outcomes, which is
# what it was raised from 300s to avoid in the first place. It was 1800s through
# Evaluation 3, where `0x52d2e0f9` (1050-1360s quiet) was lost to it under load twice.
ARTEFACTS: tuple[tuple[str, str], ...] = (
    ("rq1-smartbugs-deterministic.json",
     ("scripts/run_corpus.py --corpus corpus/smartbugs --patcher deterministic "
      "--timeout 2700 --out rq1-smartbugs-deterministic.json")),
    ("rq1-smartbugs-llm.json",
     ("scripts/run_corpus.py --corpus corpus/smartbugs --patcher llm "
      "--timeout 2700 --resume --out rq1-smartbugs-llm.json")),
    ("attackers.json",
     "scripts/validate_attackers.py --jobs 4 --out attackers.json"),
    ("rq2.json",
     "scripts/run_baseline.py --project bench/staking --contract Staking --out rq2.json"),
    ("rq2-vault.json",
     "scripts/run_baseline.py --project bench/vault --contract Vault --out rq2-vault.json"),
    ("rq2-corpus.json",
     "scripts/run_rq2_corpus.py --jobs 4 --out rq2-corpus.json"),
    ("rq4/rq4-*.json",
     ("scripts/run_ablation.py --corpus corpus/smartbugs/reentrancy --timeout 2700 "
      "--out-dir rq4")),
    ("rq4-unchecked/rq4-*.json",
     ("scripts/run_ablation.py --corpus corpus/smartbugs/unchecked_low_level_calls "
      "--arms full,no_outer_loop --timeout 2700 --out-dir rq4-unchecked")),
    ("rq4-feedback/rq4-*.json",
     ("scripts/run_ablation.py --corpus corpus/smartbugs/reentrancy "
      "--arms full,no_feedback --graph --passes 2 --blacklist-n 3 --timeout 2700 "
      "--out-dir rq4-feedback")),
    ("rq4-feedback-requires/rq4-*.json",
     ("scripts/run_ablation.py --corpus corpus/smartbugs/reentrancy "
      "--arms full,no_feedback --graph --passes 2 --blacklist-n 3 --failure-key requires "
      "--timeout 2700 --out-dir rq4-feedback-requires")),
    ("rq4-feedback-llm/rq4-*.json",
     ("scripts/run_ablation.py --corpus corpus/smartbugs/reentrancy --patcher llm "
      "--arms full,no_feedback --graph --passes 2 --blacklist-n 3 --timeout 2700 "
      "--out-dir rq4-feedback-llm")),
    # Named as `scripts/rq4a_table.py` reads them: rq4a/{llm,raw_llm,self_refine}.json.
    ("rq4a/*.json",
     ("scripts/run_corpus.py --corpus corpus/smartbugs/reentrancy --patcher ARM "
      "--timeout 2700 --resume --out rq4a/ARM.json   # ARM in llm, raw_llm, self_refine")),
    ("llm-variance/llm-rep*.json",
     ("scripts/run_corpus.py --corpus corpus/smartbugs/reentrancy --patcher llm "
      "--timeout 2700 --resume --out llm-variance/llm-repK.json   # K in 1, 2, 3")),
    ("seed-sensitivity/seed-*.json",
     ("scripts/run_corpus.py --corpus corpus/smartbugs/reentrancy --patcher deterministic "
      "--timeout 2700 --out seed-sensitivity/seed-SEED.json   # with SOLSMITH_FUZZ_SEED=SEED")),
    ("rq5-pareto.json",
     ("scripts/run_pipeline.py --bench ./bench --pareto --patcher deterministic "
      "--out rq5-pareto.json")),
)

# Committed on purpose and exempt on purpose, each with its reason. Kept as a record of
# a measurement the documents quote *as history*; regenerating them would overwrite the
# thing being quoted. Named here rather than skipped so the exemption is a decision
# somebody can read, not an omission nobody noticed.
HISTORICAL_ARTEFACTS: dict[str, str] = {
    "rq1-reentrancy.json":
        "single-class LLM pair quoted in EXPERIMENTS.md as the first quota-free run",
    "rq1-reentrancy-deterministic.json":
        "single-class deterministic pair quoted alongside it",
}

# Configuration and caches that happen to be JSON, not measurements.
NOT_ARTEFACTS = {".ess-priors.json", ".model-prices.json", "results.json"}


def registered(name: str) -> str | None:
    """The regeneration command for a committed artefact, if it is registered."""
    from fnmatch import fnmatch

    return next((how for pattern, how in ARTEFACTS if fnmatch(name, pattern)), None)


def stale_artefacts() -> list[tuple[str, str, str]]:
    """Committed artefacts not produced by the pipeline currently in the tree.

    The cross-arm banner catches two arms disagreeing with *each other*. It cannot catch
    every arm being equally out of date, and it says nothing at all about artefacts no
    table pairs -- `attackers.json` sat at a 2026-09-07 revision through three rounds of
    targeting fixes, feeding a reach table that read as current, and nothing anywhere
    said so.

    An artefact with no provenance block at all is reported as `unstamped`: it may be
    current, but nothing can show it, and a reproducibility claim that rests on "may be"
    is not one.

    Reported rather than asserted. A test that failed whenever an artefact predated the
    working tree would fail on the first line of any pipeline change and be switched off
    within a day; what is wanted is for the state to be *visible* when the tables are
    regenerated, which is the moment somebody is looking.
    """
    from glob import glob

    from solsmith.eval.provenance import driver_digest, pipeline_digest

    current = pipeline_digest()
    out: list[tuple[str, str, str]] = []
    for pattern, how in ARTEFACTS:
        for name in sorted(glob(pattern)):
            try:
                payload = json.loads(Path(name).read_text())
            except json.JSONDecodeError:                      # pragma: no cover
                payload = None
            run = (payload.get("run") if isinstance(payload, dict) else None) or {}
            digest = run.get("pipeline_digest", "")
            script = run.get("script", "")
            if digest != current:
                out.append((name, digest or "unstamped", how))
            elif script and run.get("driver_digest") != driver_digest(script):
                # The pipeline matches and the script that drove it does not -- or the
                # artefact predates driver stamping and so cannot show that it matches.
                out.append((name, f"{script} changed" if run.get("driver_digest")
                            else f"{script} unstamped", how))
    return out


def report_staleness() -> None:
    """Print which artefacts the current pipeline would no longer reproduce."""
    stale = stale_artefacts()
    if not stale:
        print("all committed artefacts match the current pipeline")
        return
    print(f"\n{len(stale)} artefact(s) predate the pipeline in this tree:", file=sys.stderr)
    for name, digest, how in stale:
        print(f"  {name}  (pipeline {digest})\n      regenerate: {how}", file=sys.stderr)


# Headline figures the *prose* states, with the artefact key each must equal.
#
# `--check` compared only the marked blocks, so the tables were guaranteed current and
# the sentences around them were not. Three documents said "48 repairs" beneath a
# generated funnel reading 63, one of them the line of the demo script that is read
# aloud; EXPERIMENTS.md said "48 exploits demonstrably closed, 27 findings resolved"
# directly under the same funnel. Each was written when it was true and left behind by a
# rerun, which is exactly what a generated block exists to prevent and exactly what the
# prose around it never got.
#
# Deliberately a short list of phrasings that can only mean the current headline, rather
# than every number in the docs. A sentence that legitimately quotes an old figure --
# "10 verified repairs became 63" -- marks its paragraph `<!-- prose-check: historical -->`.
PROSE_CLAIMS: tuple[tuple[str, str], ...] = (
    (r"\*\*(\d+) repairs\b", "repaired"),
    (r"\b(\d+) verified repairs\b", "repaired"),
    (r'"(\d+) of 143"', "repaired"),
    (r"\b(\d+) exploits demonstrably closed\b", "exploits_closed"),
    (r"\b(\d+) findings resolved\b", "findings_resolved"),
    # The LLM arm. Every pattern above reads the deterministic artefact, so the one
    # sentence in the demo script that is *read aloud* -- "Of N patches a real LLM
    # produced, M changed observable behaviour for honest users" -- was watched by
    # nothing. It said 201 and 66 against an artefact holding 307 and 77.
    (r"Of (\d+) patches a real LLM produced", "llm_attempts"),
    # Both corpus-wide phrasings, and deliberately not a bare "N changed observable
    # behaviour": README states the same shape of claim about the 31-contract reentrancy
    # class, where the right answer is a different number entirely. A guard that cannot
    # tell the two scopes apart reports a correct sentence as drift, and a guard that
    # cries wolf gets switched off.
    (r"(\d+) changed observable behaviour for honest", "llm_benign"),
    (r"\*\*(\d+) of its \d+ patches changed observable behaviour", "llm_benign"),
    # Eleven more figures drifted past this guard on 2026-09-21 -- in README, RESULTS
    # and EXPERIMENTS at once -- when the LLM arm was re-measured at the matched 900s
    # limit. Every one of them is a *cross-arm* number, which is the class the generator
    # already refuses to print without an incomparability banner. The banner cleared
    # itself when the arms matched; the hand-written sentences around it did not, so the
    # documents quoted the previous run beside a table showing this one. Phrasings are
    # kept narrow on purpose: see the note above about a guard that cries wolf.
    (r"the LLM verifies (\d+) of \d+", "llm_verified"),
    (r"the LLM verifies \d+ of (\d+)", "llm_attempts"),
    (r"the rule library verifies \d+ to the model's (\d+)", "llm_repaired"),
    (r"patcher verifies (\d+) of \d+ attempts", "det_verified_rounds"),
    (r"[Nn]o-ops fall from (\d+) to \d+", "det_noop"),
    (r"[Nn]o-ops fall from \d+ to (\d+)", "llm_noop"),
    (r"rules leave (\d+) of \d+ rounds", "det_noop"),
    (r"rules leave \d+ of (\d+) rounds", "det_rounds"),
    (r"ships (\d+) patches from the rule library", "det_shipped"),
    (r"rule library, (\d+) of them refutable", "det_refuted"),
    (r"and (\d+) from the model, \d+ of them refutable", "llm_shipped"),
    (r"from the model, (\d+) of them refutable", "llm_refuted"),
    (r"(\d+) contracts are common", "overlap_common"),
    (r"(\d+) are the rule library's alone", "overlap_only_rules"),
    (r"and (\d+) are the model's", "overlap_only_model"),
    # RQ3's split, which drifted on 2026-09-27: RESULTS said 29 of 34 and 56 of 80 beside
    # a regenerated table reading 49 of 59 and 84 of 139, because no phrasing here named
    # the vacuous/benign halves. README states the same split in different words.
    (r"overwhelmingly \*vacuous\* — (\d+) of \d+", "det_vacuous"),
    (r"overwhelmingly \*vacuous\* — \d+ of (\d+)", "det_refuted"),
    (r"\*benign divergences\* — (\d+) of \d+", "llm_benign"),
    (r"\*benign divergences\* — \d+ of (\d+)", "llm_refuted"),
    (r"a further (\d+) vacuous repairs that only the existential", "llm_vacuous"),
    (r"actually ran, (\d+) and\s+\d+\s+respectively", "det_refuted"),
    (r"actually ran, \d+ and\s+(\d+)\s+respectively", "llm_refuted"),
    (r"fails \*vacuously\* — (\d+) of its \d+", "det_vacuous"),
    (r"fails \*vacuously\* — \d+ of its (\d+)", "det_refuted"),
    (r"honest behaviour\* — (\d+) of its \d+", "llm_benign"),
    (r"honest behaviour\* — \d+ of its (\d+)", "llm_refuted"),
    # The October re-measurement split refutations three ways (lock-outs are new) and the
    # sentences were reworded to say so. Every reworded figure needs a pattern of its own,
    # or the rewording quietly retires the guard -- which is what happened to the RQ6
    # paragraph, whose figures no pattern named and which still quoted a run from before
    # token counts existed. `\s+` where a sentence wraps.
    (r"mostly \*vacuous\* — (\d+) of \d+", "det_vacuous"),
    (r"mostly \*vacuous\* — \d+ of (\d+)", "det_refuted"),
    (r"(\d+) benign divergences and \d+ lock-outs", "llm_benign"),
    (r"benign divergences and (\d+) lock-outs", "llm_lockout"),
    (r"lock-outs, (\d+) of \d+ —", "llm_honest_harm"),
    (r"lock-outs, \d+ of (\d+) —", "llm_refuted"),
    (r"\*harming\s+honest users\* — (\d+) of its \d+", "llm_honest_harm"),
    (r"\*harming\s+honest users\* — \d+ of its (\d+)", "llm_refuted"),
    (r"(\d+) change what they see and \d+ lock them out", "llm_benign"),
    (r"change what they see and (\d+) lock them out", "llm_lockout"),
    (r"\*\*(\d+) of its\s+\d+ patches changed observable behaviour", "llm_benign"),
    (r"\*\*\d+ of its\s+(\d+) patches changed observable behaviour", "llm_attempts"),
    (r"a further (\d+) locked an\s+honest caller out", "llm_lockout"),
    (r"patcher's\s+(\d+) and \d+\. A system", "det_benign"),
    (r"patcher's\s+\d+ and (\d+)\. A system", "det_lockout"),
    (r"(\d+) changed observable behaviour for honest\s+> users\*\* and (?:\d+)", "llm_benign"),
    (r"and (\d+) more locked them out", "llm_lockout"),
    (r"\*\*Its faithfulness is not\.\*\* (\d+) of \d+ attempts", "llm_benign"),
    (r"\*\*Its faithfulness is not\.\*\* \d+ of (\d+) attempts", "llm_attempts"),
    (r"rule library's (\d+) of \d+, which is", "det_benign"),
    (r"rule library's \d+ of (\d+), which is", "det_attempts"),
    (r"a further (\d+) —\s+[\d.]+%, against \d+ —", "llm_lockout"),
    (r"a further \d+ —\s+[\d.]+%, against (\d+) —", "det_lockout"),
    (r"— (\d+) against \d+\. A stronger model", "llm_repaired"),
    (r"— \d+ against (\d+)\. A stronger model", "repaired"),
    # RQ6. Figures carry thousands separators; `prose_drift` strips them. The divisor is
    # exploits closed, and when the Evaluation 3 rewrite said so -- "per closed exploit"
    # for "per verified repair" -- every pattern here stopped matching at once. The two
    # median patterns had never matched: they expected parentheses the sentence never had.
    (r"per closed exploit\*\* — (\d+) s against \d+", "llm_s_per_repair"),
    (r"per closed exploit\*\* — \d+ s against (\d+)", "det_s_per_repair"),
    (r"([\d,]+) tokens over the corpus", "llm_tokens"),
    (r"and ([\d,]+) tokens per closed", "llm_tokens_per_repair"),
    (r"repairs (\d+) contracts for nothing", "repaired"),
    (r"[Ii]ts median contract takes (\d+) s", "llm_median_s"),
    (r"against\s+the rule library's (\d+) s, and its mean", "det_median_s"),
    # The overlap counted by repairs rather than by verified contracts. The two diverged
    # once gas-only rounds could verify a contract, and the prose quotes repairs.
    (r"(\d+)\s+(?:contracts\s+)?are\s+repaired\s+by\s+both", "repair_common"),
    (r"repaired\s+by\s+both,\s+(\d+)\s+by\s+the\s+rule\s+library\s+alone", "repair_only_rules"),
)
HISTORICAL = "<!-- prose-check: historical -->"


def _timed(d: dict) -> bool:
    """Whether an artefact carries per-contract timing, which the RQ6 figures need.

    Every real corpus artefact does; a hand-built fixture often does not, and the cost
    figures are then left out of the comparison rather than invented."""
    return bool(d.get("rows")) and all("seconds" in r for r in d["rows"])


def headline_figures(d: dict, llm: dict | None = None) -> dict[str, int]:
    s = d["summary"]
    # `verified` is contracts with any accepted round; `repaired`, contracts where an
    # exploit was demonstrated and closed. They coincided until gas-only rounds could be
    # accepted, and the prose quotes repairs.
    out = {"verified": s["funnel"]["verified"],
           "repaired": sum(1 for r in d["rows"] if r.get("exploits_closed", 0)),
           "exploits_closed": s["exploits_closed"],
           "findings_resolved": s["findings_resolved"]}
    det_stats, det_blind = arm_stats(d), blindness(d)
    out["det_verified_rounds"] = det_stats["verified"]
    out["det_noop"] = det_stats["no_op"]
    out["det_rounds"] = det_stats["rounds"]
    out["det_shipped"] = det_blind["shipped"]
    out["det_refuted"] = det_blind["refuted"]
    out["det_vacuous"] = det_blind["vacuous"]
    out["det_benign"] = det_blind["benign divergence"]
    out["det_lockout"] = det_blind["lock-out"]
    out["det_attempts"] = det_stats["attempts"]
    if _timed(d):
        dc = cost(d)
        if dc["s_per_repair"] is not None:
            out["det_s_per_repair"] = round(dc["s_per_repair"])
        out["det_median_s"] = round(dc["median_s"])
    if llm:
        st = arm_stats(llm)
        bl = blindness(llm)
        out["llm_attempts"] = st["attempts"]
        out["llm_benign"] = st["buckets"]["equivalence: benign divergence"]
        out["llm_verified"] = st["verified"]
        out["llm_repaired"] = sum(1 for r in llm["rows"] if r.get("exploits_closed", 0))
        out["llm_noop"] = st["no_op"]
        out["llm_shipped"] = bl["shipped"]
        out["llm_refuted"] = bl["refuted"]
        out["llm_vacuous"] = bl["vacuous"]
        out["llm_lockout"] = bl["lock-out"]
        out["llm_honest_harm"] = out["llm_benign"] + bl["lock-out"]
        if _timed(llm):
            lc = cost(llm)
            if lc["s_per_repair"] is not None:
                out["llm_s_per_repair"] = round(lc["s_per_repair"])
            out["llm_tokens"] = lc["tokens"]
            if lc["tokens_per_repair"] is not None:
                out["llm_tokens_per_repair"] = round(lc["tokens_per_repair"])
            out["llm_median_s"] = round(lc["median_s"])
        v = verified_sets({"deterministic": d, "llm": llm})
        out["overlap_common"] = v["common"]
        out["overlap_only_rules"] = v["only_rules"]
        out["overlap_only_model"] = v["only_model"]
        fixed = [{r["path"] for r in x["rows"] if r.get("exploits_closed")} for x in (d, llm)]
        out["repair_common"] = len(fixed[0] & fixed[1])
        out["repair_only_rules"] = len(fixed[0] - fixed[1])
        out["repair_only_model"] = len(fixed[1] - fixed[0])
    return out


def prose_drift(d: dict, llm: dict | None = None) -> list[tuple[str, int, str, int, int]]:
    """Headline numbers stated in prose that disagree with the deterministic artefact.

    Returns (doc, line, key, said, should_be). Generated blocks are skipped -- they are
    already checked, and checking them twice would report one drift as two.
    """
    want = headline_figures(d, llm)
    out = []
    for path in DOCS:
        if not path.exists():
            continue
        text = path.read_text()
        generated = [(m.start(), m.end()) for m in
                     re.finditer(r"<!-- BEGIN GENERATED:.*?<!-- END GENERATED: \w+ -->",
                                 text, re.DOTALL)]
        # Paragraph, not line: these sentences wrap, so a match can start on a different
        # line from the marker that excuses it.
        paras = [(m.start(), m.end()) for m in re.finditer(r"(?:.+\n)+", text)]
        for pattern, key in PROSE_CLAIMS:
            for m in re.finditer(pattern, text):
                if any(a <= m.start() < b for a, b in generated):
                    continue
                para = next((text[a:b] for a, b in paras if a <= m.start() < b), "")
                if HISTORICAL in para:
                    continue
                if key not in want:        # that arm is not committed in this checkout
                    continue
                said = int(m.group(1).replace(",", ""))
                if said != want[key]:
                    out.append((str(path), text[:m.start()].count("\n") + 1,
                                key, said, want[key]))
    return out


def write_or_check(arms: dict[str, dict | None], check: bool) -> int:
    blocks = render_blocks(arms)
    stale = 0
    det = arms.get("deterministic")
    if det is not None:
        for doc, line, key, said, want in prose_drift(det, arms.get("llm")):
            stale = 1
            print(f"\n{doc}:{line}: prose says {said} for `{key}`, the artefact says "
                  f"{want}.\n    This one is not in a generated block -- fix the "
                  f"sentence by hand, or mark the\n    paragraph "
                  f"`{HISTORICAL}` if the old figure is quoted on purpose.")
    for path, names in DOCS.items():
        if not path.exists():
            continue
        doc = updated = path.read_text()
        for name in names:
            if name in blocks:
                updated = splice(updated, name, blocks[name], path)
        if updated == doc:
            print(f"{path}: up to date")
            continue
        if check:
            import difflib
            stale = 1
            print(f"\n{path} has DRIFTED from the artefacts. Run:\n"
                  f"    python scripts/results_table.py --write\n")
            sys.stdout.writelines(difflib.unified_diff(
                doc.splitlines(keepends=True), updated.splitlines(keepends=True),
                fromfile=f"{path} (committed)", tofile=f"{path} (regenerated)"))
            continue
        path.write_text(updated)
        print(f"{path}: updated")
    return stale


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--format", choices=["markdown", "latex"], default="markdown")
    ap.add_argument("--write", action="store_true",
                    help="update the generated blocks in docs/RESULTS.md in place")
    ap.add_argument("--check", action="store_true",
                    help="exit non-zero if docs/RESULTS.md disagrees with the artefacts")
    args = ap.parse_args()

    arms = {name: load(p) for name, p in ARMS.items()}
    if not any(arms.values()):
        print("no artefacts found; run scripts/run_corpus.py first")
        return 1

    partial = aborted(arms)
    # `--check` too, not only `--write`. Checking prose against a checkpoint compared the
    # documents with three contracts of a 143-contract run and reported "prose says 128,
    # the artefact says 3" -- a real failure described as the wrong one. Mid-run the tree
    # is not publishable, and the honest check result says that.
    if partial and (args.write or args.check):
        verb = "write" if args.write else "check the documents"
        print(f"refusing to {verb}: an arm did not finish.\n", file=sys.stderr)
        for name, path, missing in partial:
            why = ("is still running or was interrupted mid-run"
                   if (arms[name] or {}).get("run", {}).get("in_progress")
                   else "aborted on the LLM quota")
            print(f"  {name} ({path}) {why}, "
                  f"{missing} contract(s) short of the other arms", file=sys.stderr)
        print("\nThe artefact says so itself (`summary.aborted_quota`), and publishing a "
              "corpus-wide\nverified count, per-class breakdown and cost-per-repair from "
              "a short run states a\nnumber the run did not measure. Re-run the arm on a "
              "fresh quota, or drop the\npartial artefact.", file=sys.stderr)
        return 2

    if args.write or args.check:
        rc = write_or_check(arms, check=args.check)
        # After the tables, not before: the answer to "are these current?" is most useful
        # next to the tables somebody just regenerated. Advisory -- it never changes the
        # exit code, because a pipeline edit legitimately predates its re-measurement.
        report_staleness()
        for name, path, missing in partial:
            print(f"\nNOTE: `{name}` ({path}) aborted on the LLM quota and is "
                  f"{missing} contract(s) short; its figures describe a subset.",
                  file=sys.stderr)
        for name, was, now in assembled(arms):
            print(f"\nNOTE: `{name}` was assembled across two pipeline states "
                  f"({was} -> {now}) via --resume-across-pipelines. Its rows were not all "
                  f"measured by one version of the code; diff those revisions before "
                  f"treating the column as a single measurement.", file=sys.stderr)
        return rc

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

    f = facts(arms)
    if "attempt_ratio" in f:
        print("\n## Figures the prose quotes\n")
        print(f"  attempts, LLM / deterministic   {f['attempt_ratio']:.1f}x")
        print(f"  verified shortfall, LLM         {f['verified_shortfall']:.0%}")
        print(f"  LLM patches breaking benign     {f['llm_benign_divergence']}"
              f" of {f['llm_attempts']}  ({f['llm_unfaithful_share']:.0%})")
        print(f"  same, deterministic             {f['det_benign_divergence']}"
              f" of {f['det_attempts']}")

    print("\nEvery figure is a count from the artefacts in the repository root; "
          "nothing here is typed by hand.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
