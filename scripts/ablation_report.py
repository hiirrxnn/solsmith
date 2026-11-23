"""The ablation report: tables and the sentences under them, rendered from arm results.

Separate from `run_ablation.py` on purpose. Each artefact records the hash of the script
that produced it (`provenance.driver_digest`), and an artefact whose driver has changed is
stale -- which is right for anything that decides a measurement, and wrong for a sentence
in a table. With the report inside the driver, fixing a bullet that miscounted (it called
`no_planner`'s twelve lost repairs "the same verified count") made every ablation artefact
stale, and the LLM feedback sweep among them costs a full day of quota to redo. Rendering
lives here, outside that hash; what `run_ablation.py` measures stays inside it.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from solsmith.eval.ablation import get as get_ablation


def delta(value: int, base: int) -> str:
    """Signed difference from the full system.

    A measured zero prints as `±0`, not as a dash. The dash is what the `full` row itself
    carries, and rendering both the same makes "this arm changed nothing" indistinguishable
    from "this cell does not apply" -- which is the entire content of a null result. The
    first ablation to come back genuinely unchanged is exactly when that matters.
    """
    d = value - base
    return "±0" if d == 0 else f"{d:+d}"


def comparable(results: dict[str, dict]) -> tuple[set[str], dict[str, str]]:
    """Contracts every arm actually finished, and why the rest were dropped.

    A per-contract wall-clock timeout is load-dependent, not deterministic, so the same
    contract can complete in one arm and be killed in the next. That is not an ablation
    effect and it looks exactly like one: on the first reentrancy sweep
    `spank_chain_payment.sol` ran in 159-188s in three arms and hit the 300s limit in the
    fourth, which took five rounds out of that arm's funnel and made the *complete*
    system look as though it planned less than every ablation of it.

    So the table is computed over the intersection, and the dropped contracts are named.
    Reporting an arm's own total instead would silently compare different corpora.
    """
    per_arm = {arm: {Path(r["path"]).name: r for r in res["rows"]}
               for arm, res in results.items()}
    everywhere = set.intersection(*(set(v) for v in per_arm.values())) if per_arm else set()

    dropped: dict[str, str] = {}
    for name in sorted(everywhere):
        for arm, rows in per_arm.items():
            err = rows[name].get("error") or ""
            if err.startswith("timeout"):
                dropped[name] = f"{err} in `{arm}`"
                break
    return everywhere - set(dropped), dropped


def identical_to(res: dict, base: dict, keep: set[str]) -> bool:
    """Whether an arm reproduced the full system contract for contract.

    A mechanism can fire loudly and cost nothing. `no_planner` selects 22 antagonistic
    plans on the reentrancy class and changes no outcome at all, because the gas half of
    the conflicting pair -- `gas.storage_to_memory_cache` -- rewrites only 2 of the
    class's 156 functions, so the pattern the planner should have dropped was never
    applied anyway. Reporting the 22 without this reads as 22 damaged contracts.

    The rejection reasons are part of the key, and were not. Without them this compared
    four fields and the report called the result "byte-identical", which is a stronger
    claim than the check -- and on the LLM feedback arm it was the wrong one: both arms
    ran 98 rounds, verified the same 23 contracts and agreed on every stage, while the
    full system produced 20 `patcher no-op` rounds against 10. That difference *is* the
    mechanism's footprint, and it fell entirely outside what was being compared. A null
    reported from a check that cannot see the mechanism is not a null.

    Sorted rather than positional: two arms may reach the same set of outcomes in a
    different order without that being a difference worth reporting.
    """
    def key(rows):
        return {Path(r["path"]).name: (r["stage"], r["rounds"], r["accepted"],
                                       r["runtime_delta"],
                                       tuple(sorted(r.get("reject_reasons") or [])))
                for r in rows if Path(r["path"]).name in keep}
    return key(res["rows"]) == key(base["rows"])


# The equivalence buckets `_bucket` produces, in the order they are worth reading.
_REFUTING = ("equivalence: benign divergence", "equivalence: exploit not closed",
             "equivalence: honest caller locked out")


def refutation_split(res: dict, base: dict, keep: set[str]) -> tuple[dict[str, int], bool]:
    """How the oracle refuted what `no_outer_loop` shipped, and whether it adds up.

    The two arms differ in exactly one thing: whether the equivalence verdict gates
    acceptance. So a round the full system rejected *on equivalence grounds* is precisely
    a round this arm accepted and the oracle refutes -- the same round, read twice. That
    identity is what lets the split be reconstructed from the committed artefacts instead
    of needing a new field and a re-run, and the caller checks it rather than assuming
    it: the totals must match, and a mismatch means the arms diverged somewhere else and
    the split cannot be trusted.

    The distinction is the whole thesis in one column. `benign divergence` is caught by
    the universal half of CONDITIONAL equivalence, which prior work could in principle
    check. `exploit not closed` is caught only by the existential half -- the patch is
    behaviour-preserving, the detector is quiet, and the adversary still wins -- and no
    prior repair system asserts it.
    """
    unsound = sum(r.get("unsound", 0) for r in res["rows"]
                  if Path(r["path"]).name in keep)
    touched = {Path(r["path"]).name for r in res["rows"]
               if Path(r["path"]).name in keep and r.get("unsound")}
    split: Counter[str] = Counter()
    for r in base["rows"]:
        if Path(r["path"]).name in touched:
            split.update(x for x in r["reject_reasons"] if x in _REFUTING)
    return dict(split), sum(split.values()) == unsound


def funnel_over(res: dict, keep: set[str]) -> dict[str, int]:
    """Recount an arm's funnel restricted to the comparable contracts."""
    order = ["discovered", "parsed", "compiled", "planned", "patched", "verified"]
    rows = [r for r in res["rows"] if Path(r["path"]).name in keep]
    counts = dict.fromkeys(order, 0)
    for r in rows:
        counts[r["stage"]] += 1
    return {s: sum(counts[x] for x in order[i:]) for i, s in enumerate(order)}


def effort_over(res: dict, keep: set[str]) -> dict:
    """What an arm *spent*, restricted to the comparable contracts.

    Verified counts alone can miss the whole effect of a retrieval filter. Dropping
    `REQUIRES` does not necessarily change what verifies -- it changes how many rounds
    are burned finding out, and which way they fail. On the reentrancy class it converts
    undecided rounds into refuted ones, because patterns proposed on functions that
    cannot host them produce patches an actor can demonstrably defeat. A table with only
    a `verified` column would report that as "no effect".
    """
    rows = [r for r in res["rows"] if Path(r["path"]).name in keep]
    reasons: Counter[str] = Counter(x for r in rows for x in r["reject_reasons"])
    rounds = sum(r["rounds"] for r in rows)
    return {
        "rounds": rounds,
        "no_op": reasons["patcher no-op"],
        "attempts": rounds - reasons["patcher no-op"],
        "reasons": reasons,
        "unsound": sum(r.get("unsound", 0) for r in rows),
        "unchecked": sum(r.get("unchecked", 0) for r in rows),
        "conflicts": sum(r.get("conflicts_ignored", 0) for r in rows),
        # Pattern-rounds the contextual blacklist removed. Without it, a `no_feedback`
        # null cannot be read: an arm that changed nothing because the mechanism never
        # fired and one that changed nothing despite firing 37 times are different
        # findings, and the first two attempts at this ablation could not tell them apart.
        "blacklisted": sum(r.get("blacklisted", 0) for r in rows),
        # Trial admissions. Reported next to `blacklisted` because the two only mean
        # something together: the floor that stops the exclusion cascading is also the
        # thing that could make the exclusion decorative, and one column cannot say
        # which happened.
        "on_trial": sum(r.get("on_trial", 0) for r in rows),
        "on_trial_floor": sum(r.get("on_trial_floor", 0) for r in rows),
        "blacklisted_patterns": sum(
            (Counter(r.get("blacklisted_patterns") or {}) for r in rows), Counter()),
        "on_trial_patterns": sum(
            (Counter(r.get("on_trial_patterns") or {}) for r in rows), Counter()),
        "seconds": sum(r["seconds"] for r in rows),
        # `no_symbolic` can only differ from `full` where T3 concluded at all. Without
        # this column the arm is an empty row that reads as "tier 3 contributes
        # nothing", when what it measured is a class whose acceptances are all repairs.
        "t3": sum(t == "T3_SYMBOLIC" for r in rows for t in r["tiers"]),
    }


def _blacklist_notes(w) -> None:
    w("`on trial` counts the other half of the same mechanism: pattern-rounds an open "
      "breaker withheld and then handed back, either on its periodic trial or because "
      "excluding it would have left the candidate set empty. The two columns only mean "
      "something together. The floor exists because the exclusion cascaded to nothing -- "
      "22 verified repairs to 0 -- and that same floor is what could make the exclusion "
      "decorative, so an arm with `blacklisted` high and `on trial` equally high has not "
      "excluded anything; it has taken a round to arrive where it started.\n")
    w("`blacklisted` counts pattern-rounds the contextual blacklist excluded outright, "
      "as opposed to merely discounting. It is there so a null can be read: this arm "
      "returned a result identical to the full system twice, and neither artefact could "
      "say whether the mechanism had fired and changed nothing or had never fired at "
      "all. `--` on `no_feedback` is the mechanism correctly switched off; `--` on "
      "`full` means no pattern reached the threshold, which is a finding about the "
      "threshold rather than about feedback.\n")


def report(results: dict[str, dict], patcher: str) -> str:
    out: list[str] = []
    w = out.append
    keep, dropped = comparable(results)
    funnels = {arm: funnel_over(res, keep) for arm, res in results.items()}
    effort = {arm: effort_over(res, keep) for arm, res in results.items()}
    base = funnels.get("full")
    base_effort = effort.get("full")

    w("\n## RQ4 -- component ablations\n")

    # An arm that stopped early is not a weaker measurement, it is not one. Saying so
    # above the table rather than in a footnote, because the failure mode this guards
    # against is someone reading a row of zeros as a result.
    truncated = [a for a, res in results.items() if res.get("aborted_quota")]
    if truncated:
        w("> **Incomplete run.** " + ", ".join(f"`{a}`" for a in truncated)
          + " stopped early on an exhausted LLM daily quota, so "
          + ("their rows are" if len(truncated) > 1 else "its row is")
          + " a partial corpus and the `vs full` column is withheld. Re-run on a fresh"
          + " quota before reading anything into the numbers below.\n")
    # The blacklist columns and their two paragraphs describe a mechanism that is off
    # unless a sweep turns it on. Printed unconditionally, every table carried two
    # columns of `--` and two paragraphs explaining an exclusion that could not happen.
    loops = [((r.get("run") or {}).get("config") or {}).get("loop") or {}
             for r in results.values()]
    threshold = max((lp.get("failure_blacklist_n") or 0 for lp in loops), default=0)
    keys = sorted({lp.get("failure_key", "first_active") for lp in loops if lp})
    blacklist_on = threshold > 0 or any(e["blacklisted"] for e in effort.values())
    setting = (f" Contextual blacklist at threshold {threshold}, context key "
               f"{' / '.join(f'`{k}`' for k in keys) or '`first_active`'}."
               if blacklist_on else "")
    w(f"Corpus fixed, pattern library fixed, patcher = `{patcher}`, "
      f"**{len(keep)} contracts**. Each arm disables one mechanism and nothing else."
      f"{setting}\n")
    extra_head = " blacklisted | on trial |" if blacklist_on else ""
    extra_rule = "---:|---:|" if blacklist_on else ""
    w("| arm | planned | attempts | verified | vs full | unsound | undecided "
      f"| conflicts |{extra_head} disabled |")
    w(f"|---|---:|---:|---:|---:|---:|---:|---:|{extra_rule}---|")
    for arm, res in results.items():
        ab = get_ablation(arm)
        e = effort[arm]
        planned = funnels[arm]["planned"]
        ver = funnels[arm]["verified"]
        vs = "--" if base is None or arm == "full" else delta(ver, base["verified"])
        if res.get("aborted_quota") or (
                base is not None and results.get("full", {}).get("aborted_quota")):
            # Not `n/c`: that means "this arm checks something else". This means "this
            # arm did not finish", and conflating them would let a spent key present as
            # a methodological caveat.
            vs = "n/a"
        elif ab.weakens_acceptance:
            # The comparison is not available, and an empty cell says that better than a
            # number nobody should read.
            vs = "n/c"
        unsound = str(e["unsound"]) if e["unsound"] else "--"
        undec = str(e["unchecked"]) if e["unchecked"] else "--"
        confl = str(e["conflicts"]) if e["conflicts"] else "--"
        black = str(e["blacklisted"]) if e["blacklisted"] else "--"
        trial = str(e["on_trial"]) if e["on_trial"] else "--"
        extra = f" {black} | {trial} |" if blacklist_on else ""
        w(f"| `{arm}` | {planned} | {e['attempts']} | {ver} | {vs} | {unsound} | {undec} "
          f"| {confl} |{extra} {ab.disabled} |")

    # Which patterns, and by which rule. A blacklist arm that reports only totals cannot
    # say what it removed, and the diagnosis of the six repairs this mechanism once cost
    # had to be reconstructed from the patcher's rule registry because of exactly that.
    for arm, e in effort.items():
        if not e["blacklisted_patterns"]:
            continue
        w(f"\n**What `{arm}` excluded**, most often first:\n")
        for pid, c in e["blacklisted_patterns"].most_common(6):
            back = e["on_trial_patterns"].get(pid, 0)
            w(f"* `{pid}` — excluded {c}x, handed back {back}x")
        floor = e["on_trial_floor"]
        total = e["on_trial"]
        if total:
            w(f"\nOf {total} trial admissions, **{floor} were the floor** — every "
              f"candidate blacklisted, the least-discredited one let through — and "
              f"{total - floor} were the periodic trial. A high floor share means the "
              f"cascade is still happening and is being caught rather than prevented.\n")

    if blacklist_on:
        _blacklist_notes(w)
    w("\n`vs full` is the change in verified repairs against the complete system. "
      "`n/c` means **not comparable**: that arm checks less, so its `verified` column "
      "counts a weaker claim and the honest number is `unsound` instead -- patches it "
      "accepted that the full oracle **refutes**. `undecided` is held apart from that "
      "and never folded into it: those are patches the oracle could not judge, usually "
      "because no actor could exploit the original, and calling them refutations would "
      "let infrastructure failure inflate the finding.\n")

    if dropped:
        w(f"\n**{len(dropped)} contract(s) excluded from every column**, because a "
          "per-contract wall-clock timeout is machine load rather than an ablation "
          "effect, and a contract that finished in one arm and was killed in the next "
          "would move that arm's funnel for a reason that has nothing to do with the "
          "mechanism under test:\n")
        for name, why in sorted(dropped.items()):
            w(f"* `{name}` -- {why}")
        w("")

    for arm, res in results.items():
        ab, e = get_ablation(arm), effort[arm]
        run = res.get("run") or {}
        measured = bool(run.get("graph")) and int(run.get("passes") or 1) > 1
        if ab.needs_graph and not measured:
            w(f"* `{arm}`: **not measured.** {ab.description}")
            continue
        if ab.needs_graph and base is not None:
            moved = funnels[arm]["verified"] - base["verified"]
            if moved == 0:
                # `identical_to` existed and this branch never called it, so "identical
                # across every contract" was asserted from a matching `verified` count
                # alone. On the LLM arm that was false: same 98 rounds, same 23 verified,
                # same stages -- and 20 `patcher no-op` rounds against 10, which is the
                # mechanism's whole footprint.
                same = identical_to(res, results["full"], keep)
                detail = (f"{run.get('passes')} passes per arm with a graph attached, "
                          f"`FAILED_IN` and `Instance` wiped between arms.")
                if same:
                    w(f"* `{arm}`: **measured, and it changed nothing** -- identical to "
                      f"the full system across every contract, not merely equal in the "
                      f"`verified` column. {detail}")
                else:
                    base_e = effort["full"]
                    moved_work = {k: base_e["reasons"][k] - e["reasons"][k]
                                  for k in set(e["reasons"]) | set(base_e["reasons"])
                                  if base_e["reasons"][k] != e["reasons"][k]}
                    shifted = "; ".join(f"{k} {v:+d}" for k, v in sorted(moved_work.items()))
                    w(f"* `{arm}`: **same verified count, different work.** The two arms "
                      f"agree on every contract's stage, round count and accepted count, "
                      f"so the mechanism costs nothing -- but they are not the same run: "
                      f"relative to `{arm}`, the full system's rounds shift by {shifted}. "
                      f"{detail}")
                # The mechanism fires in the *full* arm; `e` here is the arm with it
                # switched off, whose `blacklisted` is 0 by construction. Reading `e`
                # printed "it is out of range" over a run that excluded 125
                # pattern-rounds -- a stale finding presented as this run's measurement.
                fired = effort["full"]["blacklisted"]
                if not fired:
                    w("  * The mechanism is live and connected. `failure_penalty` "
                      "returns 1/(1+n), the penalty reaches the MWIS objective, and "
                      "injecting a penalty of 0.02 flips **all 12** of the reentrancy "
                      "class's conflicting rounds from `vuln.cei_reorder` to "
                      "`gas.storage_to_memory_cache`. It is not disconnected -- that was "
                      "a real defect, and it was fixed before this run.")
                    w("  * **It is out of range.** A flip on this class needs a penalty "
                      "of **0.0244 or lower**, which is **40 recorded failures** of one "
                      "pattern in one structural context. Two passes over 31 contracts "
                      "put the largest single edge at 18. The gap is one of scale rather "
                      "than of wiring: a normalised gas score of ~122 against a "
                      "severity-derived ~0.9 is a wide margin, and a 1/(1+n) discount "
                      "closes it only very slowly.")
                else:
                    # The two paragraphs above explain a mechanism that could not act.
                    # This run's did, 125 times: printing "it is out of range" over that
                    # would be a stale finding presented as a measurement of this run.
                    full_e = effort["full"]
                    floor = full_e["on_trial_floor"]
                    w(f"  * **The exclusion fired and cost nothing.** "
                      f"{fired} pattern-rounds excluded outright and "
                      f"{full_e['on_trial']} handed back ({floor} by the floor, "
                      f"{full_e['on_trial'] - floor} on the periodic trial), for no change in "
                      f"verified repairs. Under a patcher that can attempt any pattern, "
                      f"that is the mechanism's honest price: it neither pays nor costs.")
            else:
                w(f"* `{arm}`: **{moved:+d} verified** against the full system, over "
                  f"{run.get('passes')} passes with a graph attached.")
            continue
        if e["unsound"]:
            w(f"* `{arm}`: shipped **{e['unsound']} patches the oracle refutes**. Every "
              f"one compiles, passes the author's tests and satisfies Slither. A further "
              f"{e['unchecked']} it accepted are undecided rather than wrong.")
            if "full" in results:
                split, consistent = refutation_split(res, results["full"], keep)
                if consistent and split:
                    vacuous = split.get("equivalence: exploit not closed", 0)
                    benign = split.get("equivalence: benign divergence", 0)
                    noun = "is a vacuous repair" if vacuous == 1 else "are vacuous repairs"
                    w(f"  * **{vacuous} {noun}** -- behaviour-preserving, "
                      f"detector silent, adversary still winning. Only the existential "
                      f"half of CONDITIONAL equivalence refuses these, and no prior "
                      f"repair system asserts it.")
                    w(f"  * {benign} changed observable behaviour on honest input, which "
                      f"the universal half catches.")
                elif split:
                    w("  * (the two arms diverged beyond the acceptance gate, so the "
                      "refutations cannot be split from these artefacts)")
        if e["conflicts"]:
            same = ("full" in results
                    and identical_to(res, results["full"], keep))
            w(f"* `{arm}`: selected **{e['conflicts']} antagonistic plans** -- pattern "
              f"pairs the graph joins with CONFLICTS_WITH. RQ2 shows one such pair ships "
              f"a broken contract that every detector calls repaired."
              + (" **None of them changed an outcome here**, contract for contract: the "
                 "mechanism fires and does not bite, because the patcher applied only "
                 "one half of each pair. That is a fact about the rule library, not "
                 "about the edges -- a patcher that can act on both halves is what makes "
                 "this arm cost something, and RQ2 is where one does."
                 if same else ""))
        if arm == "no_code_rag" and patcher == "deterministic":
            w(f"* `{arm}`: **cannot differ under this patcher.** `DeterministicPatcher` "
              f"ignores the `references` argument entirely -- it is a rule library, not a "
              f"reader -- so removing the code layer removes an input nothing consumed. "
              f"This arm needs `--patcher llm` to measure anything.")
            continue
        if arm == "no_exemplar_properties" and patcher == "deterministic":
            w(f"* `{arm}`: **cannot differ under this patcher.** It changes which "
              f"exemplars reach the prompt, and `DeterministicPatcher` reads neither. "
              f"This arm needs `--patcher llm` to measure anything; what it changes in "
              f"the prompt is measured without one by `scripts/eval_exemplars.py`.")
            continue
        if arm == "no_symbolic" and base_effort is not None and not base_effort["t3"]:
            w(f"* `{arm}`: **cannot differ on this class.** Tier 3 runs only on a STRICT round "
              f"tier 2 has passed, and the full system's accepted rounds here are repairs, "
              f"which are CONDITIONAL. It concluded on none of them, so removing it removes "
              f"nothing. Its contribution is on the whole corpus, where gas rounds reach it.")
            continue
        if base_effort is None or arm == "full" or ab.weakens_acceptance:
            # An acceptance-weakening arm's rejection profile shifts *because* those
            # rounds became acceptances, which the `unsound` bullet above already says.
            # Repeating it as "same verified count, different work" is both redundant
            # and false -- its verified count is not the same, it is not comparable.
            continue
        # An arm can leave `verified` untouched and still change what the system spends
        # and how it fails. Retrieval filtering is the clearest case: it does not decide
        # which contracts are repairable, it decides how many rounds are burned on ones
        # that are not.
        d_att = e["attempts"] - base_effort["attempts"]
        shifts = [(k, e["reasons"][k] - base_effort["reasons"][k])
                  for k in set(e["reasons"]) | set(base_effort["reasons"])]
        shifts = sorted((s for s in shifts if abs(s[1]) >= 3), key=lambda s: -abs(s[1]))
        # "Same verified count" was asserted, never checked: in October every arm that got
        # here did match the full system, and when `no_planner` began losing twelve
        # repairs the bullet went on calling it the same, under a table reading -12.
        moved = (funnels[arm]["verified"] - funnels["full"]["verified"]
                 if "full" in funnels else 0)
        if moved:
            bits = [f"{d_att:+d} attempted rounds"] if d_att else []
            bits += [f"{k} {d:+d}" for k, d in shifts]
            w(f"* `{arm}`: **{moved:+d} verified** against the full system"
              + (f" -- {'; '.join(bits)}." if bits else "."))
        elif d_att or shifts:
            bits = [f"{d_att:+d} attempted rounds"] if d_att else []
            bits += [f"{k} {d:+d}" for k, d in shifts]
            w(f"* `{arm}`: same verified count, different work -- {'; '.join(bits)}.")
    w("")
    return "\n".join(out)
