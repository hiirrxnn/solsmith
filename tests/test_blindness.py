"""What a detector-based verifier would have shipped, reconstructed from the artefacts.

The pipeline checks equivalence *after* the compile, the author's tests and the Slither
delta. So a round rejected on equivalence grounds had already passed everything prior
work checks, and is a patch such a system ships. That identity is what lets RQ3 be
answered at corpus scale without a second run — and it is only sound if the buckets are
read exactly right, which is what these tests pin.

Two ways to get it wrong, and both inflate the headline:

* counting `actor blind` or `inconclusive` as refutations. Those are rounds the oracle
  could not judge, one of them usually because no actor could reach the bug. Folding them
  in is the conflation that once had 22 real refutations filed as blindness, run
  backwards.
* merging `vacuous` with `benign divergence`. They are caught by different halves of
  CONDITIONAL equivalence, only one of which is beyond prior work's reach, and the two
  patchers fail predominantly in different ones.
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from results_table import blindness

VACUOUS = "equivalence: exploit not closed"
BENIGN = "equivalence: benign divergence"
BLIND = "equivalence: actor blind (undecided)"
INCONCLUSIVE = "equivalence: inconclusive"
NOOP = "patcher no-op"


def _arm(*rows):
    return {"rows": [{"accepted": a, "reject_reasons": list(r)} for a, r in rows]}


def test_the_two_refuted_buckets_are_counted_and_kept_apart():
    b = blindness(_arm((1, [VACUOUS, BENIGN]), (0, [VACUOUS])))
    assert b["vacuous"] == 2
    assert b["benign divergence"] == 1
    assert b["refuted"] == 3


def test_undecided_rounds_are_shipped_but_not_counted_as_refutations():
    """A detector-only verifier ships them; the oracle simply has nothing to say."""
    b = blindness(_arm((1, [BLIND, INCONCLUSIVE])))
    assert b["undecided"] == 2
    assert b["refuted"] == 0
    assert b["shipped"] == 3        # one verified + two it could not judge


def test_a_no_op_is_not_a_shipped_patch():
    """Nothing was written, so there is nothing for any verifier to ship."""
    b = blindness(_arm((0, [NOOP, NOOP])))
    assert b["shipped"] == 0
    assert b["refuted"] == 0


def test_the_share_is_refuted_over_everything_shipped():
    b = blindness(_arm((1, [VACUOUS]), (1, [BENIGN]), (0, [BLIND])))
    # shipped = 2 verified + 2 refuted + 1 undecided
    assert b["shipped"] == 5
    assert b["share"] == pytest.approx(2 / 5)


def test_an_arm_that_shipped_nothing_has_no_share_rather_than_a_crash():
    b = blindness(_arm((0, [NOOP])))
    assert b["shipped"] == 0
    assert b["share"] == 0.0


# ------------------------------------------------------------------ against the real data

ARTEFACT = ROOT / "rq1-smartbugs-deterministic.json"


@pytest.mark.skipif(not ARTEFACT.exists(), reason="corpus artefact not in this checkout")
def test_the_committed_figures_are_what_the_chapter_quotes():
    """A regression guard on `blindness` against real data, not a third copy of the docs.

    The tables themselves are generated and `results_table.py --check` keeps them in step
    with the artefact, so these numbers exist here only so that a change in how the split
    is *computed* fails loudly rather than silently redrawing every table. Updating them
    is expected whenever the corpus artefact is replaced; updating them without being able
    to say which change moved them is not.

    Moved twice on 2026-09-10/11, both times for a reason that can be named.

    First, three targeting fixes -- `select_target` choosing the subject contract, `_body`
    following `is` clauses into a base, and `for_contract` resolving inherited functions
    -- took verified 48 -> 60 and shipped 139 -> 156. `vacuous` rose with them (29 -> 42):
    more rounds reach the oracle, and on this corpus most of what reaches it is a repair
    that leaves the exploit open.

    Then two soundness fixes took verified 60 -> 63 and shipped 156 -> 170. A per-round
    `forge inspect` failure had been raising out of `optimise` and costing the whole
    contract, which recovered seven contracts; and `security_delta` stopped collapsing
    co-located findings of the same check, which raises `shipped` because a function with
    three `unchecked-send` findings is now three findings rather than one.

    Third, 2026-09-15: a re-measurement on the current tree, 460 rounds -> 486. Everything
    scaled with the extra rounds and `verified` did not move at all -- shipped 170 -> 177,
    refuted 52 -> 56, undecided 55 -> 58, vacuous 46 -> 47, benign divergence 6 -> 9. That
    is the shape to expect from more rounds reaching the oracle on the same corpus: the
    denominator grows, the refutation share drifts 30.6% -> 31.6%, and the repairs that
    survive the oracle stay exactly where they were. One contract newly reached `planned`.

    Fourth, 2026-09-17, and worth naming precisely because it is *small*. A re-run on the
    identical tree gave identical stages, identical round counts and identical `verified`
    -- and shipped 177 -> 176, refuted 56 -> 54, benign divergence 9 -> 8. **The
    deterministic arm is not bit-deterministic at the rejection-reason level**, because
    tier 2 is a fuzz campaign: which counterexample it finds varies between runs, so a
    round rejected as a benign divergence in one run can be rejected as vacuous in
    another. `verified` has been stable across every re-run; the refutation split moves by
    one or two. A change of this size in these fields is noise, not a finding -- which is
    also why `verified` is the number the chapter leads with.

    Fifth, 2026-09-17: the per-contract limit raised from 300s to 900s. Timeouts fell 6 ->
    1, four contracts that had been cut off reached a plan, rounds rose 486 -> 613 and
    shipped 176 -> 198 -- and `verified` stayed at 63. The limit had been discarding real
    work, none of which produced a repair. It also showed `verified` is stable only *away
    from* the timeout boundary: at 300s, `rubixi.sol` (253s) flipped one re-run to 62.

    Sixth, 2026-09-24/27: the whole artefact set re-measured on one pipeline (a45f3c9d),
    with fuzzing seeded *and single-threaded* -- forge's parallel fuzzing races, so a seed
    alone did not reproduce a run -- and the per-contract limit at 1800s, because
    single-threading lengthened the heaviest contracts past 900s. The verified set is the
    same 63 contracts. shipped 198 -> 200, refuted 58 -> 59 (vacuous 48 -> 49), undecided
    77 -> 78; benign divergence unchanged. The ten rounds in "measurement failed" are
    patches that do not compile: an interim note here called them broken tests, which
    was wrong. `forge build --json` exits 0 on a compile error, so `ForgeRunner.build`
    never caught one and the failure surfaced later as forge output that was not JSON;
    `reject_details` records it and `results_table.compile_failures` counts it. Fourth's
    caveat no longer holds -- at a fixed seed on one thread the arm is bit-reproducible at
    the rejection-reason level, which is what makes these pins exact.

    Seventh, 2026-10-05: re-measured on 94025a55, which adds the ordinary-user lock-out
    probe, refuses a contract whose baseline gas probe does not build, and stops generated
    test parameters shadowing the deployments. verified 63 -> 64 (all 63 kept, plus
    0x0cbe050f, whose benign test had been mis-targeted by a shadowed parameter); shipped
    200 -> 202; refuted 59 -> 68, now split three ways: vacuous 48, benign divergence 7,
    and 13 lock-outs, 10 of which September could only call undecided (undecided 78 -> 70).

    Eighth, 2026-10-13/18: re-measured on 316bb3ec, the Evaluation 2 snapshot. `verified`
    here counts accepted *rounds*, and since gas-only rounds can be accepted it no longer
    equals the contracts repaired: 84 rounds over 78 verified contracts, 73 of them repairs
    with an exploit closed. shipped 202 -> 243 (three new rules, eight contracts the tooling
    used to lose, rounds that reach the oracle); refuted 68 -> 40, and the fall is the oracle,
    not the patcher -- vacuous 48 -> 29 because the unchecked-call actor stopped counting a
    call that paid no one as the exploit, benign divergence 7 -> 8 net of a gas-starved test
    frame and a helper compared by raw address no longer refuting unchanged behaviour,
    lock-out 13 -> 3 because access control is no longer proposed on user-facing functions.
    Undecided 70 -> 119: rounds the old actor wrongly refuted, now honestly undecided, plus
    the new rounds.
    """
    import json

    b = blindness(json.loads(ARTEFACT.read_text()))
    assert b["verified"] == 84
    assert b["refuted"] == 40
    assert b["vacuous"] == 29
    assert b["benign divergence"] == 8
    assert b["lock-out"] == 3
    assert b["shipped"] == 243
    # The invariant behind the split, which is what actually needs guarding: every
    # refutation is exactly one of the three, and nothing is counted twice.
    assert b["refuted"] == b["vacuous"] + b["benign divergence"] + b["lock-out"]


# ------------------------------------------------------------------ RQ6

def _timed(*rows):
    return {"rows": [{"accepted": a, "rounds": n, "seconds": sec, "reject_reasons": []}
                     for a, n, sec in rows]}


def test_median_and_mean_elapsed_are_reported_separately():
    """The finding lives in the gap between them.

    The model's median contract is faster than the rule library's and its mean is nine
    times slower, because a handful retry against a rate limit for minutes. A single
    average would hide the shape and understate the bill.
    """
    from results_table import cost

    c = cost(_timed((1, 1, 10), (1, 1, 10), (0, 1, 1000)))
    assert c["median_s"] == 10
    assert c["mean_s"] == pytest.approx(340)


def test_seconds_per_repair_is_unknown_when_nothing_verified():
    """Not zero, and not a ZeroDivisionError."""
    from results_table import cost

    assert cost(_timed((0, 1, 10)))["s_per_repair"] is None


def test_rounds_are_measured_over_contracts_that_reached_the_loop():
    """A contract that never planned anything ran no rounds and is not a fast contract."""
    from results_table import cost

    assert cost(_timed((1, 3, 10), (1, 3, 10), (0, 0, 1)))["median_rounds"] == 3


# ------------------------------------- the existential half, checked against the actors

def test_nothing_is_verified_that_no_actor_can_exploit():
    """The one way the CONDITIONAL obligation could be unsound rather than pessimistic.

    A repair counts only if the exploit it closes was demonstrably open, so a contract the
    pipeline verified while `validate_attackers.py` says no actor can exploit it would mean
    the existential half was discharged against an actor that cannot act. Every other
    disagreement between the two measurements is conservative -- a blind actor rejects a
    correct repair, which costs a result and claims nothing false.

    The two are measured differently on purpose (the validator hand-builds a finding and
    targets the largest contract in a file; the pipeline passes Slither's findings and
    targets the contract under repair), so their counts are not expected to agree. This
    intersection is the part that must.
    """
    import json
    from pathlib import Path as _P

    reach_path = _P(__file__).resolve().parents[1] / "attackers.json"
    if not (reach_path.exists() and ARTEFACT.exists()):          # pragma: no cover
        pytest.skip("needs both the corpus arm and the reach measurement")

    from solsmith.eval.provenance import rows_of

    reach = {_P(r["path"]).name: r
             for r in rows_of(json.loads(reach_path.read_text()))}
    rows = {_P(r["path"]).name: r
            for r in rows_of(json.loads(ARTEFACT.read_text()))}
    blind = {k for k, r in reach.items() if r.get("verdict") == "actor_blind"}
    # Contracts that claim a closed exploit. `stage == "verified"` also holds for a
    # contract verified on a gas optimisation alone, which claims no exploit -- BlackJack's
    # `constant` -- and an actor that cannot reach it says nothing about its soundness.
    verified = {k for k, r in rows.items() if r.get("exploits_closed", 0)}
    unsound = sorted(verified & blind)
    assert not unsound, (
        "these contracts were verified -- meaning an exploit was demonstrated against the "
        f"original -- while the actor validator reports no actor can exploit them: {unsound}"
    )
