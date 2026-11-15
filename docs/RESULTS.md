# Results

Draft chapter. Every table between `<!-- BEGIN GENERATED -->` markers is written by
`scripts/results_table.py --write` from the committed artefacts, and
`scripts/results_table.py --check` -- which `tests/test_results_doc.py` runs -- fails if
this file and those artefacts disagree.

That check exists because the previous version of this sentence claimed the numbers were
generated when they had been generated *once*. A rerun moved `unchecked_low_level_calls`
from 10 verified to 13 and `arithmetic` from 4 to 5, two classes were missing from the
table entirely, and the headline said 44 repairs directly beneath a funnel reading 48. A
convention that everyone means to follow is not a mechanism.

## Setup

**Corpus.** SmartBugs-curated: 143 Solidity contracts, each annotated with the
vulnerability class it is known to contain, drawn from real incidents and the SWC
registry. 142 of the 143 are Solidity 0.4.x, which is a property of the population and
not of the sample — this is what historically exploited code looks like.

**Arms.** Two patchers over the identical pipeline, differing only in who writes the
patch:

* **deterministic** — a rule library. Explicitly not a contribution; it exists to
  separate what the *pipeline* achieves from what the *model* achieves. It registers
  rules for **11 of the pattern library's 19 patterns** (`memory_for_local`, `cei_reorder`,
  `nonreentrant_guard`, `check_return_value`, `explicit_overflow_check`,
  `access_control_modifier`, `blockhash_window`, `pull_over_push`, `storage_to_memory_cache`,
  `cached_array_length`, `immutable_or_constant`), so a round that selects any of the other eight can only
  no-op. That coverage is the explanation for the rule library's no-op count in RQ4a,
  and it is a
  confound wherever an arm changes *which* pattern is selected rather than how it is
  patched — see RQ4b's feedback arm, where, until the reentrancy guard had a rule,
  excluding the one repair the patcher could apply promoted one it could not.
* **LLM** — `gemini-flash-lite`, temperature 0, with knowledge-graph retrieval.

**Ablation arms** are a second, orthogonal axis, used in RQ4b: seven configurations of
the *pipeline* with the patcher held fixed, each disabling exactly one mechanism
(`solsmith/eval/ablation.py`). They run on the reentrancy class rather than the full
corpus, and always with the deterministic patcher, because that arm reproduces exactly
and the LLM's run-to-run variance is wider than most of the differences being resolved.

**Acceptance.** A round is accepted only if the patched contract is behaviourally
indistinguishable from the original on fuzzed benign input **and** an adversarial actor
that demonstrably robs the original demonstrably fails against the patch. Slither's
verdict is recorded but is never the acceptance criterion.

**Scope of the corpus figures.** RQ1, RQ3, RQ4a and RQ6 are over all 143 contracts; RQ2
is over the two `bench/` projects, which are small enough to check by hand, and then over
every SmartBugs contract where a gas rewrite and a repair conflict; RQ5 is over `bench/vault`;
RQ4b is over the 31-contract reentrancy class, with `no_outer_loop` repeated on the
52-contract unchecked-call class. Every table names its own denominator, and no
figure here is a rate over a population it was not measured on.

## RQ1 — how many repairs verify?

<!-- BEGIN GENERATED: funnel -->
```
discovered 143 -> parsed 140 -> compiled 139 -> planned 137 -> patched 103 -> verified 103
```

Of the 103 verified, **92 are repairs** -- an exploit demonstrated on the original and closed by the patch -- and 11 verified on a gas optimisation alone.
<!-- END GENERATED: funnel -->

**92 repairs, every one with its exploit demonstrated against the original and then
demonstrably blocked** -- and 11 more contracts verified on a gas optimisation alone, which
are counted apart because they close nothing. Every repair is at tier T2 (differential
fuzzing). Tier 3 settles 13 of the 119 accepted rounds: it runs only on a STRICT round tier
2 has passed, so a repair, which is CONDITIONAL, does not reach it, and those 13 are gas
rewrites proved rather than sampled.

The funnel losses before `planned` are worth stating plainly. 3 contracts Slither cannot
parse and 1 (`parity_wallet_bug_1`, pinned to solc 0.4.9, which forge cannot drive) are
third-party limits. Of the 2 that compile but never reach a plan, `roulette` has no pattern
whose preconditions hold and `governmental_survey` cannot be deployed (a non-payable
constructor that requires ether). In October this list was ten long: seven were SolSmith's own measurement
failing before any patch was tried, fixed in 2f8173b.

<!-- BEGIN GENERATED: per_class -->
| class | n | planned | repaired | rate | optimised only |
|---|---:|---:|---:|---:|---:|
| `unchecked_low_level_calls` | 52 | 51 | 42 | **81%** | 2 |
| `reentrancy` | 31 | 29 | 26 | **84%** | 0 |
| `access_control` | 18 | 17 | 11 | **61%** | 3 |
| `arithmetic` | 15 | 15 | 9 | **60%** | 2 |
| `bad_randomness` | 8 | 8 | 2 | **25%** | 2 |
| `denial_of_service` | 6 | 6 | 1 | **17%** | 0 |
| `other` | 3 | 3 | 1 | **33%** | 1 |
| `front_running` | 4 | 4 | 0 | 0% | 1 |
| `short_addresses` | 1 | 1 | 0 | 0% | 0 |
| `time_manipulation` | 5 | 3 | 0 | 0% | 0 |
<!-- END GENERATED: per_class -->

### Gas on the benchmark

A repair is allowed to cost gas and an optimisation is not, so the two are reported apart:
over each arm's verified contracts, how many saved runtime gas and how many paid for their
repair, each by median. Until 2026-10-13 this table could not exist -- the gas probe for a
contract too old for forge-std kept deploying the pre-patch bytecode, and every legacy
contract read +0. A probe that hit the block gas limit on some fuzzed input measures the
limit, not the patch, and is counted as *exhausted*.

<!-- BEGIN GENERATED: gas -->
| arm | verified | runtime saved | median saving | runtime cost | median cost | unchanged | exhausted |
|---|---:|---:|---:|---:|---:|---:|---:|
| deterministic | 103 | 23 | -2,907 | 40 | +2,638 | 40 | 0 |
| LLM | 101 | 27 | -2,100 | 45 | +15 | 29 | 0 |
<!-- END GENERATED: gas -->

The low rows divide into three kinds, and only one is a limitation:

* `short_addresses` is one contract in a residual category. It is listed because the table
  is generated from the corpus, and omitting a class because it verified nothing is how a
  funnel becomes a highlight reel.
* `front_running` has **no repair pattern defined**, and the gas-limit half of
  `denial_of_service` is out of scope (`docs/BUILD_ORDER.md` §13): both need an attack across
  several transactions, which is not built. Declared scope, not a silent gap.
* `bad_randomness` and `time_manipulation` have patterns, actors and refutations: no local
  rewrite supplies entropy an attacker does not control, so the patches are written and the
  adversary still wins. Discussed under RQ4.

## RQ2 — is the joint formulation necessary?

Five arms over one contract carrying an antagonistic pair (a storage-caching candidate
that is also a CEI violation):

| arm | author tests | runtime gas | Slither findings |
|---|---|---:|---|
| `joint` | **7/7 ok** | **−88** | 1 → 0 |
| `gas_first` | 6/7 **broken** | +0 | 1 → 0 |
| `vuln_first` | 6/7 **broken** | +0 | 1 → 0 |
| `gas_first_guarded` | 6/7 **broken** | +0 | 1 → 0 |
| `vuln_first_guarded` | 7/7 ok | −88 | 1 → 0 |

Two results. Sequential composition is lossy **in both directions** — neither order
survives, because the gas pass hoists a repeated read into a local, the repair pass moves
the state writes ahead of the external call, and the surviving `emit` then reports the
pre-decrement value forever. Each rewrite is correct alone.

And **every arm reports 1 → 0 findings**, including the three that ship a broken
contract. A detector-based verifier cannot distinguish the working contract from the
broken one. This is the empirical case for the differential oracle, on a contract small
enough to check by hand.

### RQ2 at benchmark scale

The case study was built to contain a conflict. On SmartBugs the same three arms run on
every contract where the sequential plans hold a cross-family CONFLICTS_WITH pair or a gas
rewrite a safety edge refuses, with one patcher and one library. The oracle judges each
arm's final contract and is in no arm's loop, so the arms differ only in whether
cross-family edges are read; every arm is judged by the same actors.

<!-- BEGIN GENERATED: rq2_corpus -->
39 of 143 contracts have a function where the arms can differ (76 functions); the arms run there.

| arm | contracts changed | functions judged | upheld | vacuous | benign divergence | lock-out | undecided | does not compile | contracts broken |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `joint` | 39 | 148 | 30 | 2 | 19 | 15 | 82 | 0 | 4 |
| `gas_first` | 39 | 150 | 32 | 2 | 19 | 15 | 82 | 0 | 4 |
| `vuln_first` | 39 | 150 | 20 | 14 | 19 | 15 | 82 | 0 | 4 |

Functions where the arms disagree:

| function | `joint` | `gas_first` | `vuln_first` |
|---|---|---|---|
| `PERSONAL_BANK.Collect(uint256)` | upheld | upheld | vacuous |
| `PrivateBank.CashOut(uint256)` | upheld | upheld | vacuous |
| `ACCURAL_DEPOSIT.Collect(uint256)` | upheld | upheld | vacuous |
| `PRIVATE_ETH_CELL.Collect(uint256)` | upheld | upheld | vacuous |
| `BANK_SAFE.Collect(uint256)` | upheld | upheld | vacuous |
| `PrivateDeposit.CashOut(uint256)` | upheld | upheld | vacuous |
| `ETH_VAULT.CashOut(uint256)` | upheld | upheld | vacuous |
| `ETH_FUND.CashOut(uint256)` | upheld | upheld | vacuous |
| `DEP_BANK.Collect(uint256)` | upheld | upheld | vacuous |
| `Private_Bank.CashOut(uint256)` | upheld | upheld | vacuous |
| `PrivateBank.CashOut(uint256)` | upheld | upheld | vacuous |
| `ETH_VAULT.CashOut(uint256)` | upheld | upheld | vacuous |
| `PandaAuction.bidOnSiringAuction(uint256,uint256)` | unchanged | upheld | upheld |
| `PandaMinting.createGen0Auction(uint256)` | unchanged | upheld | upheld |
<!-- END GENERATED: rq2_corpus -->

**Composition order decides twelve repairs.** Applied security-first, the storage cache
lands on top of the overflow guard and rewrites the guard's own read to a value cached
before the external call; under reentrancy the guard checks a stale balance and the exploit
stays open. On twelve functions `joint` and `gas_first` uphold the repair and `vuln_first`
leaves the exploit open -- the twelve `Collect`/`CashOut` functions of the bank family, the
same functions RQ4b's `no_planner` arm loses by the same mechanism. Applied gas-first, the
cache is written before the guard and the guard reads storage fresh, so `gas_first`
upholds what `joint` does. The joint planner reaches the safe outcome without being told
which order is safe: it reads the `CONFLICTS_WITH` edge and does not apply the cache where
it conflicts. Sequential composition is order-dependent on this benchmark; joint planning
is not. The result is the Evaluation 2 snapshot's, reproduced on the wider rule set.

**Joint planning leaves two functions alone.** It judges 148 functions against the
sequential arms' 150: on two of PandaCore's functions the joint plan keeps a repair and a
rewrite apart and changes nothing, where each sequential arm applies its half and upholds
it. That is the one cost in the table, and everything else outside the twelve agrees.

## RQ3 — what a detector-based verifier would have shipped

The same question RQ4b's `no_outer_loop` arm answers on one class, asked of the whole
corpus and both patchers — and answerable from the committed artefacts without a second
run. Equivalence is checked *after* the compile, the author's tests and the Slither
delta, so a round rejected on equivalence grounds had already passed everything prior
work checks. It is a patch such a system ships.

<!-- BEGIN GENERATED: blindness -->
| arm | patches a detector-only verifier ships | of those, refuted | vacuous | benign divergence | lock-out |
|---|---:|---:|---:|---:|---:|
| deterministic | 338 | **30** (9%) | 3 | 5 | 22 |
| LLM | 431 | **44** (10%) | 6 | 11 | 27 |
<!-- END GENERATED: blindness -->

**What the rule library's refutations are.** 22 of its 30 are lock-outs, 5 change what
honest users see, and 3 are *vacuous*: Parity's `kill`, `U_BANK.Collect`, and DrainMe's
`becomePlayer`, whose owner check anyone passes through the misnamed constructor. A prior
system could in principle catch the benign divergences with a differential test suite over
benign inputs, but not the lock-outs, which pass a one-directional benign check by
construction; and nothing but running the attack catches the vacuous repairs.

This chapter used to report the rule library as mostly vacuous, 50 of 74, and that was the
oracle's defect rather than the patcher's: of the 52 rounds in that bucket on the campaign
before the audit, 34 were harnesses too large to deploy, 10 were lock-outs read as silence,
5 a seed workload that ran dry, 1 an actor out of gas, and 2 genuine (`docs/BUILD_ORDER.md`
§14). Every verdict that moved was replayed on forge.

**The larger number is the one the table does not show.** 338 patches pass everything a
detector-based verifier checks, and 30 are refuted. Another 188 are rounds where no actor
could show an exploit on the original, so nothing is known about the repair: this system
records them undecided, and a verifier that stops at the detector ships them as fixed. Only
119 of the 338 are accepted here, each demonstrated. The existential half's contribution is
less the 3 patches it proves vacuous than the 188 it declines to call repairs.

**The model's row has the same shape.** 431 of its patches pass every detector-level
check and 44 are refuted -- 27 lock-outs, 11 that change what honest users see, 6 vacuous
-- with 254 more undecided. At Evaluation 3 this row read 62 refuted, 30 of them vacuous.
The model's rounds were not replayed one by one as the rule library's were; the arm was
re-run on the audited oracle, and its vacuous count fell as the rule library's did while
its lock-outs rose from 8 to 27, which is what the same correction looks like on patches
that differ from run to run.

**What this table counts, precisely.** Of the rounds this pipeline actually ran, 30 and
44 respectively were patches a detector-based verifier would have accepted and
differential execution refutes. That is sound per round: each of them had passed the
compile, the tests and the Slither delta at the moment it was judged.

It is *not* the claim that a real `no_outer_loop` run ships exactly that many, though on
this pipeline it does: on the 31-contract reentrancy class the full system refuted 1 round
and `no_outer_loop` shipped 1 refuted patch, and on the 52 contracts of
`unchecked_low_level_calls`, 17 against 17. The two can differ, and earlier snapshots did:
both arms run the same rounds, and `no_outer_loop` accepts every round the full system
refuted, but once it has shipped a patch its later rounds are judged against code that
patch already changed, and some of those verdicts come back *undecided* rather than
refuted. Shipping a patch changes what the next round sees.

So the counterfactual is not a simple relabelling of the full arm's rejections, and
`run_ablation.py` refuses to split the refutations when the totals disagree rather than
reporting a split computed from a broken assumption. The per-round count above does not
depend on the counterfactual and stands either way. A second caveat, smaller: for a pure
*optimization* round the gas gate runs after equivalence, so such a round might have been
rejected for no gas improvement rather than shipped — an upper bound on STRICT rounds,
exact on CONDITIONAL ones, and this corpus is almost entirely the latter.

## RQ4a — does the LLM patcher earn its place?

Both arms over the same 143 contracts, on identical pipeline code, LLM at temperature 0
with no quota failures.

<!-- BEGIN GENERATED: arms -->
| arm | attempts | no-op | verified | survival | exploits closed |
|---|---:|---:|---:|---:|---:|
| deterministic | 354 | 389 | 119 | **33.6%** | 94 |
| LLM | 634 | 154 | **131** | 20.7% | 66 |
<!-- END GENERATED: arms -->

<!-- BEGIN GENERATED: overlap -->
Verified sets: **88 in common**, 15 only the rule library, 13 only the model (`0x7541b76c`, `FibonacciBalance`, `crypto_roulette`, `etherpot_lotto`, `insecure_transfer`, `list_dos`, `lottery`, `lucky_doubler`, `odds_and_evens`, `send_loop`, `short_address_example`, `spank_chain_payment`, `token`).
<!-- END GENERATED: overlap -->

**Read the LLM column as approximate.** An early pair of runs of one class on identical code
at temperature 0 gave 5 and 7 verified from 70 and 56 rounds -- the provider's sampling is
not reproducible and each different patch changes what the next round plans, so the
divergence compounds down the funnel. The deterministic arm is exactly reproducible and
is the load-bearing measurement; the LLM arm establishes the *shape* of the difference,
not its third significant figure.

How wide that is, measured: the full LLM arm on the reentrancy class, repeated on
identical code.

<!-- BEGIN GENERATED: llm_variance -->
| run | repaired | verified rounds | refuted | undecided | no-op | tokens |
|---|---:|---:|---:|---:|---:|---:|
| `rq4a/llm.json` | 26 | 33 | 4 | 34 | 29 | 424,536 |
| `llm-variance/llm-rep1.json` | 27 | 34 | 2 | 35 | 25 | 455,158 |
| `llm-variance/llm-rep2.json` | 26 | 30 | 4 | 33 | 27 | 432,302 |
| `llm-variance/llm-rep3.json` | 27 | 34 | 3 | 35 | 29 | 425,009 |

Across 4 runs the arm repairs **26–27** contracts; **26** are repaired in every run and 27 in at least one.
<!-- END GENERATED: llm_variance -->

<!-- BEGIN GENERATED: rejections -->
| why a round was rejected | deterministic | LLM |
|---|---:|---:|
| no rule / no change | 389 | 154 |
| undecided (actor could not exploit the original) | 188 | 254 |
| refuted -- patch left the exploit open | 3 | 6 |
| refuted -- behaviour changed on honest input | 5 | 11 |
| refuted -- locked an honest caller out | 22 | 27 |
| rejected -- the patched contract does not compile | 0 | 143 |
<!-- END GENERATED: rejections -->

**The model's breadth is real.** No-ops fall from 389 to 154: a rule library cannot
anticipate the shapes real code takes, and its rules leave 389 of 743 rounds with nothing
to apply.

**Its faithfulness, measured this way, matches the rule library's.** 11 of 634
attempts — **1.7%** — changed observable behaviour on honest input, against the
rule library's 5 of 354, which is 1.4%; and a further 27 locked an honest caller out,
against 22. Those patches compile and they silence the detector. In the Evaluation 2
snapshot the model's rate was twice the rule library's, and at Evaluation 3 both read
about 4.5%. Both fell with the audit of the oracle (`docs/BUILD_ORDER.md` §14), whose
fuzzer had been free to name the harness's own actors as honest callers. What remains on
either arm is mostly the lock-out: an owner check or a guard placed where an ordinary
depositor has to pass.

**Survival rate is the metric that follows.** More attempts is not more repairs: the model
attempts 1.79x as often and repairs **29% fewer** — 65 against 92. A stronger model
raises the denominator; only a more faithful one raises the ratio. Reporting repair counts
hides this entirely. Its verified-round count (131) exceeds the rule library's (119),
and that is gas, not repair: 36 of the contracts it verifies are verified on a gas rewrite
alone, against the rule library's 11, and 45 of its accepted rounds are gas rewrites the
symbolic tier settled, against 13.

**Where the model loses its repairs.** 28 contracts are repaired by the rule library and
not by the model: 18 unchecked calls, 6 access control, 2 arithmetic, and one each of bad
randomness and `other`. On those 28 the model's rounds end undecided (44), written as
nothing (32) or not compiling (22) far more often than refuted (20). It is not writing
wrong repairs there so much as failing to land one the actor can be shown to stop:
143 of its patches across the corpus do not compile, against none of the rule library's.

**Correcting the direction of an earlier claim.** These same tables once read "the LLM
earns its place, and narrowly", on a verified set that was a strict superset of the rule
library's. It is not, and the reversal is not the model getting worse: before
`select_target`, the subject of a repair was whichever contract happened to be declared
first in the file, and a model that rewrites the whole file sometimes repaired the right
one by accident. Counted by repairs, 64 contracts are repaired by both, 28 by the rule
library alone and **one** by the model alone: `0x7541b76c` (U_BANK), a contract the
deterministic CEI rule *declines* -- its state write sits inside the call's success branch,
so hoisting it would debit on a failed transfer -- and the model wrote a repair for a shape
a line-moving rule correctly refuses to touch. The thirteen contracts the overlap above
lists as the model's alone are that one repair plus twelve gas optimisations verified on
their own.

### Against the same model without the system

The comparison above is rule library against model. The question a reviewer asks first is
the other one: is the system doing anything a well-prompted model does not do by itself?
Three arms over the reentrancy class, one variable -- how the patch is produced. `raw_llm`
is a single pass with no plan, no library, no preconditions and no retrieval;
`self_refine` iterates on its own critique with no compiler, fuzzer or analyser; `llm` is
the full system. Everything downstream -- target, harness, tiered oracle, funnel -- is
identical, so a baseline cannot ship an unsound patch through *this* funnel; what differs
is how many rounds each burns, how its failures split between refuted and undecided, and
what a verified repair costs.

<!-- BEGIN GENERATED: rq4a -->
31 contracts every arm finished.

`refuted` is a patch the oracle disproved -- a benign divergence, an honest caller locked out, or an exploit left open. `undecided` is a round that concluded nothing, which is infrastructure or actor blindness and must not be read as either.

| arm | planned | patched | verified | rounds | no-op | refuted | undecided |
|---|---:|---:|---:|---:|---:|---:|---:|
| `llm` | 29 | 28 | **28** | 114 | 29 | 4 | 34 |
| `raw_llm` | 29 | 27 | **27** | 113 | 2 | 11 | 48 |
| `self_refine` | 29 | 27 | **27** | 114 | 2 | 17 | 48 |

**What it cost.** Tokens are the whole spend of the arm, including `self_refine`'s critique and revision calls.

| arm | prompt | completion | USD | tokens / verified | USD / verified |
|---|---:|---:|---:|---:|---:|
| `llm` | 316,269 | 108,267 | n/a | 15,162 | n/a |
| `raw_llm` | 198,133 | 161,566 | n/a | 13,322 | n/a |
| `self_refine` | 909,169 | 300,711 | n/a | 44,810 | n/a |

- The full system verifies **1 more** than `raw_llm` on the same 31 contracts.
- The full system verifies **1 more** than `self_refine` on the same 31 contracts.
<!-- END GENERATED: rq4a -->

**On this class the system does not out-repair a plain prompt; the oracle does the work.**
The full system verifies 28 contracts against 27 for each baseline, but the one-contract
difference the table reports is inside the arm's own spread: four runs of the full arm verify
27 or 28 and repair 26 or 27, and each baseline repairs 27. What differs is how the arms fail
and what they spend. The full system's patches are refuted in 4 rounds, against 11 and 17
-- most of them lock-outs on every arm -- and leave fewer rounds undecided (34, against 48 and
48). It no-ops more (29 against 2 and 2), because the plan names a pattern the model then
declines rather than rewriting freely. A single unplanned prompt (`raw_llm`) is the cheapest
per verified contract, 13,322 tokens against the full system's 15,162; self-refinement spends
44,810 -- about three times as much -- for the same 27. So the knowledge graph's contribution
on reentrancy is fewer wrong patches, not more right ones, and the repair count is set by the
actors and the oracle that every arm shares. That is the claim this chapter can support; that
a planned, retrieval-guided model repairs *more* is not, on this corpus.

## RQ4b — which components are load-bearing?

Each arm disables exactly one mechanism, holding corpus, pattern library, patcher and
compiler fixed. `--patcher deterministic`, so the table reproduces exactly; the LLM arm's
run-to-run variance is wider than most of the differences here.

**On the larger class the outer loop decides the result.** The same two arms over the
52-contract `unchecked_low_level_calls` class: `no_outer_loop` ships **17 patches the oracle
refutes** and 75 it cannot judge, against the full system's 42 repairs on that class.

**Where the outer loop's case rests.** `no_outer_loop` accepts on what prior work accepts
on -- a clean compile, the author's tests, no new Slither finding. On unchecked calls 17 of
those acceptances are refuted by the full oracle, every one of them compiling, passing the
tests and satisfying the detector: 14 lock-outs, 2 that change honest behaviour and 1
vacuous. On reentrancy the same arm ships 1 refuted patch and 37 undecided ones. A
detector-only verifier ships little that is demonstrably wrong on either class; what it
ships in quantity is what it cannot know, and the existential half, `∃x ∈ Adversarial.
C(x) ≠ C'(x)`, which no prior repair system asserts, is what keeps those out of the repair
count.

**Two arms cannot say anything here, and the table says so rather than scoring them zero.**
`no_code_rag` removes an input the rule library never reads. `no_symbolic` is null on this
class for a reason of its own: tier 3 runs only on a STRICT round tier 2 has passed, and
this class's accepted rounds are repairs, which are CONDITIONAL. Across the corpus it
settles 13 accepted rounds and refutes one, `EtherLotto.play`, a storage cache that compiled,
passed the tests, satisfied Slither and survived 4096 fuzz runs; the input it found is the
10-wei ticket, on which the cached pot is stale.

**The planner is load-bearing.** `no_planner` selects 38 plans containing a
`CONFLICTS_WITH` pair and repairs **14** of the full system's 26 contracts. The twelve it
loses are the `Collect`/`CashOut` bank family of RQ2, by the same mechanism: the overflow
guard is applied, the storage cache is applied after it and rewrites the guard's own read
to a value cached before the external call, and under reentrancy the guard checks a stale
balance. Two experiments, one on the planner and one on composition order, fail the same
twelve repairs for the same reason.

**The precondition filter now costs work, not repairs.** `no_constraints` repairs the same
26 contracts as the full system, at 156 attempted rounds against 70 and 71 lock-outs against
0. Without the `REQUIRES` filter, access control is proposed on the functions every
depositor calls, and the ordinary-user probe refuses it. At Evaluation 3 this arm lost nine
repairs that way, because the real repair in the same round was refused with the owner
check; a lock-out now follows up without the check (`docs/BUILD_ORDER.md` §14), so the repair
survives and the filter's contribution is the rounds it saves.

<!-- BEGIN GENERATED: rq4 -->
Corpus fixed, pattern library fixed, patcher = `deterministic`, **31 contracts**. Each arm disables one mechanism and nothing else.

| arm | planned | attempts | verified | vs full | unsound | undecided | conflicts | disabled |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `full` | 29 | 70 | 26 | -- | -- | -- | -- | (nothing) |
| `no_code_rag` | 29 | 70 | 26 | ±0 | -- | -- | -- | code_rag |
| `no_constraints` | 29 | 156 | 26 | ±0 | -- | -- | -- | constraints |
| `no_outer_loop` | 29 | 70 | 29 | n/c | 1 | 37 | -- | outer_loop |
| `no_planner` | 29 | 69 | 19 | -7 | -- | -- | 38 | planner |
| `no_safety_edges` | 29 | 70 | 26 | ±0 | -- | -- | -- | safety_edges |
| `no_symbolic` | 29 | 70 | 26 | n/c | -- | -- | -- | symbolic |

`vs full` is the change in verified repairs against the complete system. `n/c` means **not comparable**: that arm checks less, so its `verified` column counts a weaker claim and the honest number is `unsound` instead -- patches it accepted that the full oracle **refutes**. `undecided` is held apart from that and never folded into it: those are patches the oracle could not judge, usually because no actor could exploit the original, and calling them refutations would let infrastructure failure inflate the finding.

* `no_code_rag`: **cannot differ under this patcher.** `DeterministicPatcher` ignores the `references` argument entirely -- it is a rule library, not a reader -- so removing the code layer removes an input nothing consumed. This arm needs `--patcher llm` to measure anything.
* `no_constraints`: same verified count, different work -- +86 attempted rounds; equivalence: honest caller locked out +71; equivalence: inconclusive +12; equivalence: actor blind (undecided) -10; equivalence: exploit not closed +3.
* `no_outer_loop`: shipped **1 patches the oracle refutes**. Every one compiles, passes the author's tests and satisfies Slither. A further 37 it accepted are undecided rather than wrong.
  * **1 is a vacuous repair** -- behaviour-preserving, detector silent, adversary still winning. Only the existential half of CONDITIONAL equivalence refuses these, and no prior repair system asserts it.
  * 0 changed observable behaviour on honest input, which the universal half catches.
* `no_planner`: selected **38 antagonistic plans** -- pattern pairs the graph joins with CONFLICTS_WITH. RQ2 shows one such pair ships a broken contract that every detector calls repaired.
* `no_planner`: **-7 verified** against the full system -- -1 attempted rounds; equivalence: exploit not closed +12.
* `no_symbolic`: **cannot differ on this class.** Tier 3 runs only on a STRICT round tier 2 has passed, and the full system's accepted rounds here are repairs, which are CONDITIONAL. It concluded on none of them, so removing it removes nothing. Its contribution is on the whole corpus, where gas rounds reach it.
<!-- END GENERATED: rq4 -->

### The self-improvement arm, measured separately

`no_feedback` is the one arm that cannot run alongside the others. It needs a live Neo4j
graph and two passes over the corpus -- a `FAILED_IN` edge written on contract 40 can only
change retrieval from contract 41 -- and `--graph` forces `--jobs 1`, because with four
workers which contract sees which edge is a race and an ablation that does not reproduce
measures nothing. Both arms take both passes: `feed_evidence` writes `Instance` evidence in
*every* arm, so pass one moves the ESS evidence pass two plans against, and a one-pass
`no_feedback` against a two-pass `full` would differ in evidence as well as in feedback.

**The mechanism is live, it is no longer catastrophic, and on the final pipeline it costs
one repair.** Measured at threshold 3 on this class. The first run put `full` at **0
verified**, with 29 of 31 contracts producing no round at all: the exclusion cascaded --
the top repair tripped, the next was proposed in its place, failed, tripped too, until
retrieval returned nothing -- and it could not recover, because an excluded pattern is
never proposed, so never succeeds, so `record_success` never clears its streak. A circuit
breaker with no half-open state.

Both are fixed. The breaker now counts what it withholds and admits one trial every
`failure_trial_every` suppressions, and it refuses to empty the candidate set: when every
survivor is blacklisted, the least-discredited one goes through on trial.

**Re-measured on the final pipeline, the blacklist costs one repair.** At threshold 3 on
this class `full` verifies 25 against `no_feedback`'s 26 with the rule library (the
generated table below). The one contract it costs is `0x01f8c4e3` (PERSONAL_BANK):
`vuln.nonreentrant_guard` -- now a pattern the rule library can apply -- is the pattern
most often excluded, 42 times with 15 handed back, and on that contract the exclusion
withholds the repair the round needed. Under the model the last measurement read 23
against 24, on the Evaluation 3 pipeline (the table after it).

**The coverage confound is closed, and with it most of what the blacklist used to cost.**
An earlier sweep put `full` at 16 against 22 and traced the losses to rule-library
coverage: excluding `vuln.cei_reorder` promoted `vuln.nonreentrant_guard`, which then had
no rule, so the round wrote nothing. Two changes remove that mechanism: the guard has a
rule now (a mutex modifier, 87ca2a0), and a rejected round is charged only to the patterns
the patcher actually applied, with a no-op charged to nothing (ecc1980).

**What used to cost repairs was the attribution, not the globality.** The
requirement-scoped key below is one breaker per pattern by construction -- a global
blacklist, as GasAgent's is -- and on October's pipeline it took the full system from 22
verified to 12. With attribution fixed it costs two repairs: the one the contextual key
costs and `0x23a91059`, which still verifies on a gas rewrite, so the table's `verified`
column shows a difference of one. The earlier reading -- that globality is what destroys repairs, and that the
contextual design rests on that contrast -- does not survive: the ten were lost to failures
charged against patterns that had not been applied, which a global breaker accumulates
fastest. With honest attribution the two keys differ by one repair on this class, and the case for
the contextual key has to be made on another corpus or not at all.

> **The one measurement not repeated on the final pipeline.** `rq4-feedback-llm/` is the
> Evaluation 3 run (pipeline 8222b178). Refreshing it is four passes of the model over the
> class, two to three days of the free-tier quota, and nothing else in this chapter or in
> the thesis reads it. Its two arms are comparable with each other and not with the tables
> above; `scripts/reproduce.py --only rq4-feedback-llm` re-measures it.

**Under `--patcher llm` the price was also one repair, but the run underneath is not the
same.** The same two arms with the model, which will attempt any pattern the planner
selects (`rq4-feedback-llm/`):

| arm | planned | attempts | verified | blacklisted | on trial |
|---|---:|---:|---:|---:|---:|
| `full` | 29 | 76 | **23** | 94 | 55 |
| `no_feedback` | 29 | 91 | **24** | -- | -- |

The rule library's two arms differ on one contract; the model's differ on eight. `full`
repairs one contract `no_feedback` does not (`0x627fa62c`), loses two it does
(`0xb93430ce`, `0x23a91059`), and accepts one round where `no_feedback` accepts two on
five more. Across the class its rounds shift by *undecided −13* and *no-op +19*: the
mechanism stops proposing patterns whose rounds keep ending undecided, and the model,
handed what is left, writes nothing more often. **On this class it buys no repairs and
spends fewer rounds** -- 76 attempts against 91.

**And under the model the cascade is caught, not prevented.** 17 of the 55 trial
admissions were the floor -- every candidate blacklisted, the least-discredited one let
through -- against none under the rule library. The model's failures spread over more
patterns (`gas.short_circuit_ordering` is excluded 11 times and handed back 22), so more
functions reach the point where nothing survives the blacklist. The floor is doing the
work it was added for; a lower threshold would make it do more.

Single run, and the LLM arm's run-to-run variance is wide (RQ4a: repeated runs of the
reentrancy class differ by a repair or two): read the −1 as "no large effect in either direction",
not as a measured cost.

<!-- BEGIN GENERATED: rq4_feedback -->
Corpus fixed, pattern library fixed, patcher = `deterministic`, **31 contracts**. Each arm disables one mechanism and nothing else. Contextual blacklist at threshold 3, context key `first_active`.

| arm | planned | attempts | verified | vs full | unsound | undecided | conflicts | blacklisted | on trial | disabled |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `full` | 29 | 63 | 25 | -- | -- | -- | -- | 74 | 26 | (nothing) |
| `no_feedback` | 29 | 70 | 26 | +1 | -- | -- | -- | -- | -- | feedback |

**What `full` excluded**, most often first:

* `vuln.nonreentrant_guard` — excluded 42x, handed back 15x
* `vuln.explicit_overflow_check` — excluded 32x, handed back 11x

Of 26 trial admissions, **0 were the floor** — every candidate blacklisted, the least-discredited one let through — and 26 were the periodic trial. A high floor share means the cascade is still happening and is being caught rather than prevented.

`on trial` counts the other half of the same mechanism: pattern-rounds an open breaker withheld and then handed back, either on its periodic trial or because excluding it would have left the candidate set empty. The two columns only mean something together. The floor exists because the exclusion cascaded to nothing -- 22 verified repairs to 0 -- and that same floor is what could make the exclusion decorative, so an arm with `blacklisted` high and `on trial` equally high has not excluded anything; it has taken a round to arrive where it started.

`blacklisted` counts pattern-rounds the contextual blacklist excluded outright, as opposed to merely discounting. It is there so a null can be read: this arm returned a result identical to the full system twice, and neither artefact could say whether the mechanism had fired and changed nothing or had never fired at all. `--` on `no_feedback` is the mechanism correctly switched off; `--` on `full` means no pattern reached the threshold, which is a finding about the threshold rather than about feedback.


`vs full` is the change in verified repairs against the complete system. `n/c` means **not comparable**: that arm checks less, so its `verified` column counts a weaker claim and the honest number is `unsound` instead -- patches it accepted that the full oracle **refutes**. `undecided` is held apart from that and never folded into it: those are patches the oracle could not judge, usually because no actor could exploit the original, and calling them refutations would let infrastructure failure inflate the finding.

* `no_feedback`: **+1 verified** against the full system, over 2 passes with a graph attached.
<!-- END GENERATED: rq4_feedback -->

**The same sweep under the requirement-scoped context key.** Keying a failure on the
precondition the pattern `REQUIRES` was proposed as the fix for the key above, which
describes the function rather than the pattern. It is not one: stage S1 admits a pattern
only when every precondition it requires is active, so the requirement key is the same on
every function the pattern applies to -- one breaker per pattern, a global blacklist by
construction (`kg/store.py:failure_context`). Measured on the same pipeline:

<!-- BEGIN GENERATED: rq4_feedback_requires -->
Corpus fixed, pattern library fixed, patcher = `deterministic`, **31 contracts**. Each arm disables one mechanism and nothing else. Contextual blacklist at threshold 3, context key `requires`.

| arm | planned | attempts | verified | vs full | unsound | undecided | conflicts | blacklisted | on trial | disabled |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `full` | 29 | 67 | 25 | -- | -- | -- | -- | 51 | 18 | (nothing) |
| `no_feedback` | 29 | 70 | 26 | +1 | -- | -- | -- | -- | -- | feedback |

**What `full` excluded**, most often first:

* `vuln.nonreentrant_guard` — excluded 42x, handed back 15x
* `vuln.explicit_overflow_check` — excluded 9x, handed back 3x

Of 18 trial admissions, **0 were the floor** — every candidate blacklisted, the least-discredited one let through — and 18 were the periodic trial. A high floor share means the cascade is still happening and is being caught rather than prevented.

`on trial` counts the other half of the same mechanism: pattern-rounds an open breaker withheld and then handed back, either on its periodic trial or because excluding it would have left the candidate set empty. The two columns only mean something together. The floor exists because the exclusion cascaded to nothing -- 22 verified repairs to 0 -- and that same floor is what could make the exclusion decorative, so an arm with `blacklisted` high and `on trial` equally high has not excluded anything; it has taken a round to arrive where it started.

`blacklisted` counts pattern-rounds the contextual blacklist excluded outright, as opposed to merely discounting. It is there so a null can be read: this arm returned a result identical to the full system twice, and neither artefact could say whether the mechanism had fired and changed nothing or had never fired at all. `--` on `no_feedback` is the mechanism correctly switched off; `--` on `full` means no pattern reached the threshold, which is a finding about the threshold rather than about feedback.


`vs full` is the change in verified repairs against the complete system. `n/c` means **not comparable**: that arm checks less, so its `verified` column counts a weaker claim and the honest number is `unsound` instead -- patches it accepted that the full oracle **refutes**. `undecided` is held apart from that and never folded into it: those are patches the oracle could not judge, usually because no actor could exploit the original, and calling them refutations would let infrastructure failure inflate the finding.

* `no_feedback`: **+1 verified** against the full system, over 2 passes with a graph attached.
<!-- END GENERATED: rq4_feedback_requires -->

## RQ5 — the gas/security frontier

<!-- BEGIN GENERATED: rq5 -->
11 weightings, alpha on gas and beta = 1 - alpha on security. Each row is a full pipeline run at that weighting, not a predicted plan.

| alpha | runtime gas | deploy gas | repairs (ORR) | no regression | JOR |
|---:|---:|---:|---:|---:|---:|
| 0.0 | +0.0655% | -0.1403% | 0% | 100% | 100% |
| 0.1 | +0.0655% | -0.1403% | 0% | 100% | 100% |
| 0.2 | +0.0655% | -0.1403% | 0% | 100% | 100% |
| 0.3 | +0.0655% | -0.1403% | 0% | 100% | 100% |
| 0.4 | +0.0655% | -0.1403% | 0% | 100% | 100% |
| 0.5 | +0.0655% | -0.1403% | 0% | 100% | 100% |
| 0.6 | +0.0655% | -0.1403% | 0% | 100% | 100% |
| 0.7 | +0.0655% | -0.1403% | 0% | 100% | 100% |
| 0.8 | +0.0655% | -0.1403% | 0% | 100% | 100% |
| 0.9 | +0.0655% | -0.1403% | 0% | 100% | 100% |
| 1.0 | +0.0655% | -0.1403% | 0% | 100% | 100% |

    gas      ----------------------  (flat)   alpha 0 -> 1
    repairs  ----------------------  (flat)

**Flat.** Every weighting produced the same measured outcome. Two different things produce that, they are not distinguishable from these rows, and this script does not have the evidence to choose between them:

1. **The plan never changed.** Where only one pattern is applicable to a function, or where a contract's gas candidate and its repair sit on different functions and never compete for a slot, the planner selects the same set at every alpha. `bench/vault` is that shape by design -- it is RQ2's control, chosen because nothing interacts on it.
2. **The plan changed and the patcher could not act on the difference.** A weighting that drops a pattern changes nothing measurable if that pattern was a no-op on this contract anyway. This is the live case on `bench/vault`: `solsmith frontier` shows `Vault.withdraw` dropping `vuln.access_control_modifier` at alpha=1.0, and the rule-based patcher declines that pattern here regardless, because Vault declares no owner-like state variable for the guard to reference.

The second is a statement about the *patcher*, not about the contracts, and it is the one that bites: a frontier cannot appear until the weighting moves a pattern the patcher will actually apply. Run `solsmith frontier <file>` to see which case holds -- it prints the plan per alpha and costs no Foundry time. Reporting the flat line is honest; asserting a cause this data cannot show would not be.
<!-- END GENERATED: rq5 -->

## RQ6 — what a repair costs

<!-- BEGIN GENERATED: cost -->
| arm | rounds (median) | s/contract median | mean | elapsed | s per repair | tokens | tokens per repair | USD | USD per repair |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| deterministic | 3 | 65 | 117 | 4.7 h | **178** | 0 | 0 | $0.0000 | **$0.0000** |
| LLM | 4 | 70 | 134 | 5.3 h | **289** | 5,294,763 | 80,224 | $0.7511 | **$0.0114** |
<!-- END GENERATED: cost -->

**The model costs 1.6x more wall clock per closed exploit** — 289 s against 178 — and that
compounds the comparison above rather than restating it: it attempts 1.79x as often,
repairs 29% fewer, and each exploit it does close takes about 60% longer to obtain.
The divisor is exploits closed, not contracts repaired or rounds accepted: the rule library
closes 94 on its 92 repaired contracts and the model 66 on its 65, and a gas-only round,
which is accepted and repairs nothing, is in neither.

**The money is small and the ratio is not.** 5,294,763 tokens over the corpus cost
**$0.7510** at `gemini-flash-lite` list price — **$0.0114 and 80,224 tokens per closed
exploit**, against a rule library that repairs 92 contracts for nothing. That is the
reason to report cost in tokens as well as dollars: the dollar amount is a property of this
month's pricing on the cheapest available model, and the token count is a property of the
system.

`seconds` is awake time inside a worker rather than CPU time (since 8e5abbb a machine that
sleeps mid-run is not billed for it), and for the LLM arm much of it is spent waiting on
the API. Its median contract takes 70 s against the rule library's 65 s, and its mean
(134 s against 117 s) carries the tail: a handful of contracts retry against a rate limit
for minutes. For a cost question the tail is the bill, so both are reported. Both medians
fell from Evaluation 3 (127 s and 92 s) although both arms run more rounds than they did.
The artefacts record a contract's time as one figure, so this section does not apportion
the fall between the verifier's changes and the machine's load on the day.

**How comparable the two rows are.** Both arms ran on the same pipeline revision
(0a9061b4) with the same settings, four contracts in parallel, and each artefact records
its `jobs`, configuration and toolchain. The LLM arm was assembled over several days with
`--resume` as the free-tier quota allowed, on that one revision throughout; its elapsed
time therefore includes no idle waiting between days, but it does include each day's
rate-limit retries, which a paid key would not incur.

## A note on the committed artefacts

Every artefact this chapter is generated from was measured on one pipeline revision
(0a9061b4), each stamped with its pipeline digest, configuration and toolchain, with one
exception that is named where it is used: `rq4-feedback-llm/`, the feedback arms under
the model, is the Evaluation 3 measurement (8222b178). `scripts/results_table.py --check`
fails while any document disagrees with the artefacts, and `--write` lists every artefact
the code in the tree would no longer reproduce, which is how that exception stays visible.

One row was re-measured on its own. On 2026-11-11 `self_refine` lost `spank_chain_payment` to
the provider (HTTP 503, "this model is currently experiencing high demand"), and `--resume`
re-runs only quota casualties, so the outage would have been kept as though the contract had
been measured. The row was dropped and the contract run again with the registered command on
2026-11-15; the artefact's `run.resumed_from` records it. It did not verify either time, but
its 15 rounds and 963,634 tokens are in the arm's cost now, which is why self-refinement costs
three times the full system per verified contract and not, as the outage made it read, less.

## Threats to validity

**The binding constraint is getting the actor to the bug, not the patcher and no longer
the actor.** 188 rounds of the rule library's 354 attempts are undecided because no actor
robbed the original, so the honest denominator for a repair-rate claim is *contracts whose
exploit an actor can demonstrate* rather than *contracts in the corpus*. But the actors
reach **76%** of the contracts they decide when measured in isolation (`attackers.json`,
80 of 105), against a 53% undecided rate per attempted round in the pipeline -- and
intersected per contract, the blind rounds fall almost entirely on contracts that verify
anyway (43 of 44; docs/EXPERIMENTS.md, RQ2b). The
two measurements differ in how the finding is built and which contract is targeted, not
in the actors.

Most of this project's measured gains -- 10 verified repairs became 63 -- came from actor
synthesis, with **no change to patch generation at any point**.
<!-- prose-check: historical -->

**Every result is one sample of the fuzzer.** Until the final re-measurement the fuzz
seed was drawn fresh on every run, so re-runs of identical code disagreed -- only
`verified` reproduced, and the refutation split did not. Every artefact now uses one
fixed seed (`SOLSMITH_FUZZ_SEED`, recorded in each artefact's `run.config`), and two
seeded runs of the reentrancy class matched on every field of all 31 rows. That makes the
results reproducible and also makes each one a single sample, so how much a different
sample moves them is measured rather than assumed:

<!-- BEGIN GENERATED: seeds -->
| fuzz seed | verified | refuted: exploit left open | refuted: honest behaviour changed | undecided |
|---|---:|---:|---:|---:|
| `0x1` | 32 | 1 | 0 | 37 |
| `0x2` | 32 | 1 | 0 | 37 |
| `0x2a` | 32 | 1 | 0 | 37 |
| `0x3` | 32 | 1 | 0 | 37 |
| `0x4` | 32 | 1 | 0 | 37 |

Across 5 seeds `verified` ranges **32–32** and refutations **1–1**.
<!-- END GENERATED: seeds -->

Claims worth making are the ones that survive that range.

**An LLM is not deterministic even at temperature 0.** Four runs of the reentrancy class
on identical code repair 26, 27, 26 and 27 contracts (RQ4a), so every single-run LLM
figure here carries about that much spread, and differences of one or two -- the feedback
arm's −1 among them -- are inside it.

**Two classes are structurally out of reach of a single-function patcher.**
`ether_lotto` decides its winner with `uint(sha3(block.timestamp)) % 2` and the adversary
chooses the timestamp; closing that needs entropy the attacker does not control —
commit-reveal, a VRF or an oracle — which spans several functions and at least two
transactions. Every patch confined to the function is vacuous, a detector accepts all of
them, and only running the attack refuses them.

**The corpus is 0.4.x.** Conclusions about repair difficulty may not transfer to modern
Solidity, where the compiler removes the arithmetic class outright.

**Every repair here rests on sampling, not proof.** The symbolic tier settles 13 of the
rule library's accepted rounds and 45 of the model's, and every one is a gas rewrite. It
runs only on a STRICT round, and `symbolic_eligible` admits a function only with no loop,
no external call and at most four repeated state reads. A repair is CONDITIONAL, and for
reentrancy and unchecked-call — 83 of the 143 contracts — the external call *is* the
vulnerability. So no repair in this chapter is proved: each is an exploit demonstrated on
the original and then blocked over 4096 fuzzed runs. `no_symbolic` therefore cannot differ
from the full system on the reentrancy class, which the RQ4b table states rather than
scoring as a zero.

**The ablation table is one class, one patcher.** RQ4b runs on the 31-contract reentrancy
class with the rule library, because that arm reproduces exactly. Two of its seven arms
cannot say anything under that patcher by construction. The arms that do move it --
`no_planner` losing 12 of 26 repairs, `no_constraints` spending 86 more rounds for the
same 26, `no_outer_loop` shipping 1 refuted patch here and 17 on unchecked calls -- are measured on one or two classes, and how
they move on the others is not measured. What generalises from it is RQ3, which asks the
same question of both patchers over all 143 contracts and answers it the same way.
