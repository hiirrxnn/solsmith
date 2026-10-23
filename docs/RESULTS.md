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
  rules for **10 of the pattern library's 18 patterns** (`cei_reorder`,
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
and RQ5 are over the two `bench/` projects, which are small enough to check by hand; RQ4b
is over the 31-contract reentrancy class. Every table names its own denominator, and no
figure here is a rate over a population it was not measured on.

## RQ1 — how many repairs verify?

<!-- BEGIN GENERATED: funnel -->
```
discovered 143 -> parsed 140 -> compiled 139 -> planned 136 -> patched 78 -> verified 78
```

Of the 78 verified, **73 are repairs** -- an exploit demonstrated on the original and closed by the patch -- and 5 verified on a gas optimisation alone.

1 of the 3 contracts that compiled but never reached a plan were stopped by the 1800s per-contract wall-clock limit rather than by anything the pipeline decided.
<!-- END GENERATED: funnel -->

**73 repairs, every one with its exploit demonstrated against the original and then
demonstrably blocked** -- and 5 more contracts verified on a gas optimisation alone, which
are counted apart because they close nothing. All at tier T2 (differential fuzzing).

The funnel losses before `planned` are worth stating plainly. 3 contracts Slither cannot
parse and 1 (`parity_wallet_bug_1`, pinned to solc 0.4.9, which forge cannot drive) are
third-party limits. Of the 3 that compile but never reach a plan, `roulette` has no pattern
whose preconditions hold, `governmental_survey` cannot be deployed (a non-payable
constructor that requires ether), and `0x52d2e0f9` ran past the 1800s per-contract limit --
it verified in 1054s in the validation run on the same pipeline, so it is a timing loss,
not a verdict. In October this list was ten long: seven were SolSmith's own measurement
failing before any patch was tried, fixed in 2f8173b.

<!-- BEGIN GENERATED: per_class -->
| class | n | planned | repaired | rate | optimised only |
|---|---:|---:|---:|---:|---:|
| `unchecked_low_level_calls` | 52 | 50 | 35 | **67%** | 2 |
| `reentrancy` | 31 | 29 | 24 | **77%** | 0 |
| `access_control` | 18 | 17 | 8 | **44%** | 0 |
| `arithmetic` | 15 | 15 | 6 | **40%** | 1 |
| `bad_randomness` | 8 | 8 | 0 | 0% | 1 |
| `denial_of_service` | 6 | 6 | 0 | 0% | 0 |
| `front_running` | 4 | 4 | 0 | 0% | 0 |
| `other` | 3 | 3 | 0 | 0% | 1 |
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
| deterministic | 78 | 14 | -2,100 | 29 | +11,165 | 35 | 0 |
| LLM | 60 | 13 | -2,100 | 21 | +18 | 23 | 3 |
<!-- END GENERATED: gas -->

The zeros divide into three kinds, and only one is a limitation:

* `other` and `short_addresses` are SmartBugs' residual categories, four contracts
  between them. They are listed because the table is generated from the corpus and
  omitting a class because it verified nothing is how a funnel becomes a highlight reel.
* `front_running` and `denial_of_service` have **no repair pattern defined**. Declared
  scope, not a silent gap.
* `bad_randomness` and `time_manipulation` have a pattern, an actor, and refutations —
  the model writes patches and the adversary still wins. Discussed under RQ4.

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
| `joint` | 39 | 126 | 24 | 11 | 4 | 14 | 42 | 31 | 8 |
| `gas_first` | 39 | 109 | 24 | 1 | 4 | 14 | 42 | 24 | 9 |
| `vuln_first` | 39 | 130 | 12 | 13 | 4 | 14 | 42 | 45 | 9 |

Functions where the arms disagree:

| function | `joint` | `gas_first` | `vuln_first` |
|---|---|---|---|
| `BasicToken.transfer(address,uint256)` | vacuous | does not compile | does not compile |
| `SmartBillions.addHashes(uint256)` | vacuous | unchanged | does not compile |
| `SmartBillions.commitDividend(address)` | vacuous | does not compile | does not compile |
| `SmartBillions.disinvest()` | vacuous | does not compile | does not compile |
| `SmartBillions.invest(address)` | vacuous | does not compile | does not compile |
| `SmartBillions.pay(uint256)` | vacuous | unchanged | does not compile |
| `SmartBillions.payWallet()` | vacuous | unchanged | does not compile |
| `SmartBillions.playSystem(uint256,address)` | vacuous | unchanged | does not compile |
| `SmartBillions.putHash()` | vacuous | unchanged | does not compile |
| `StandardToken.transferFrom(address,address,uint256)` | vacuous | unchanged | does not compile |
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
| `daoPOLSKAtokens.FundsTransfer()` | does not compile | unchanged | does not compile |
| `daoPOLSKAtokens.refundTRA()` | does not compile | unchanged | does not compile |
| `PandaAuction.bidOnSiringAuction(uint256,uint256)` | unchanged | does not compile | does not compile |
| `PandaAuction.createSaleAuction(uint256,uint256,uint256,uint256)` | does not compile | unchanged | does not compile |
| `PandaAuction.createSaleAuctionERC20(uint256,address,uint256,uint256,uint256)` | does not compile | unchanged | does not compile |
| `PandaAuction.createSiringAuction(uint256,uint256,uint256,uint256)` | does not compile | unchanged | does not compile |
| `PandaAuction.switchSaleAuctionERC20For(address,uint256)` | does not compile | unchanged | does not compile |
| `PandaAuction.withdrawAuctionBalances()` | does not compile | unchanged | does not compile |
| `PandaAuction.withdrawERC20Balance(address,address)` | does not compile | unchanged | does not compile |
| `PandaBase._createPanda(uint256,uint256,uint256,uint256[2],address)` | unchanged | does not compile | does not compile |
| `PandaBase.getWizzTypeOf(uint256)` | does not compile | unchanged | does not compile |
| `PandaBreeding._triggerCooldown(PandaBase.Panda)` | does not compile | unchanged | does not compile |
| `PandaBreeding.breedWithAuto(uint256,uint256)` | unchanged | does not compile | does not compile |
| `PandaCore.withdrawBalance()` | does not compile | unchanged | does not compile |
| `PandaMinting._computeNextGen0Price()` | does not compile | unchanged | does not compile |
| `PandaMinting.createGen0Auction(uint256)` | unchanged | does not compile | does not compile |
| `PandaMinting.createPanda(uint256[2],uint256,uint256)` | does not compile | unchanged | does not compile |
| `PandaOwnership._memcpy(uint256,uint256,uint256)` | does not compile | unchanged | does not compile |
| `Splitter.fundPuppets()` | does not compile | unchanged | does not compile |
<!-- END GENERATED: rq2_corpus -->

**One confound first.** Between a fifth and a third of the judged functions in every arm
do not compile, and the cause is a rule-library bug rather than composition: the scalar
storage cache declared every cached local `uint256`, so caching an `address` or a `bool`
fails on every compiler line (fixed for the next re-measurement, 5883e32). It hits all three
arms, the joint one included, so it says nothing about planning -- but it is most of why 8
or 9 contracts per arm read as broken.

**Composition order decides twelve repairs.** Applied security-first, the storage cache
lands on top of the overflow guard and rewrites the guard's own read to a value cached
before the external call; under reentrancy the guard checks a stale balance and the exploit
stays open. `vuln_first` upholds 12 where the others uphold 24, and the twelve it loses are
the twelve `Collect`/`CashOut` functions RQ4b's `no_planner` arm loses by the same mechanism.
Applied gas-first, the cache is written before the guard and the guard reads storage fresh,
so `gas_first` upholds the same 24 as `joint`. The joint planner reaches the safe outcome
without being told which order is safe: it reads the `CONFLICTS_WITH` edge and does not
apply the cache where it conflicts. Sequential composition is order-dependent on this
benchmark; joint planning is not.

**Joint planning is not free.** It changes more functions (126 judged, against 109
gas-first), and 10 more of its rounds are vacuous: repairs it proposes on functions the
family-local passes left alone -- most of them `SmartBillions`, two in ERC-20 transfers --
whose exploits stay open. Those are rounds a joint plan spends, not repairs it loses.

## RQ3 — what a detector-based verifier would have shipped

The same question RQ4b's `no_outer_loop` arm answers on one class, asked of the whole
corpus and both patchers — and answerable from the committed artefacts without a second
run. Equivalence is checked *after* the compile, the author's tests and the Slither
delta, so a round rejected on equivalence grounds had already passed everything prior
work checks. It is a patch such a system ships.

<!-- BEGIN GENERATED: blindness -->
| arm | patches a detector-only verifier ships | of those, refuted | vacuous | benign divergence | lock-out |
|---|---:|---:|---:|---:|---:|
| deterministic | 243 | **40** (16%) | 29 | 8 | 3 |
| LLM | 372 | **71** (19%) | 28 | 33 | 10 |
<!-- END GENERATED: blindness -->

**The two patchers fail in opposite directions, and only one direction is catchable by
anything short of the existential obligation.** The rule library's refutable patches are
mostly *vacuous* — 29 of 40 — because a line-moving rule writes something syntactically
correct that fails to close the hole. The model's mostly harm honest users — 33 benign
divergences and 10 lock-outs, 43 of 71 — because a model rewrites boldly, changes what
honest users see, and sometimes adds a guard that refuses them outright. A prior system could in
principle catch the benign divergences with a differential test suite over benign inputs,
but not the lock-outs, which pass a one-directional benign check by construction; and
nothing but running the attack catches the vacuous repairs.

So the case for the outer loop is not the same case for both patchers. Against a rule
library it is mostly the existential half. Against a model it is mostly the universal half
and the ordinary-user probe, with a further 28 vacuous repairs that only the existential
half reaches.

Both counts fell sharply from October's (68 and 174), and almost none of the fall is the
patchers getting better. Most of it is the oracle getting more accurate about what it
refutes: the unchecked-call actor had been counting a call that paid no one as the exploit,
which refuted correct repairs as vacuous; a test frame starved of gas by a BLS precompile,
and a helper contract compared by raw address, refuted unchanged behaviour as benign
divergence; and access control is no longer proposed on user-facing functions, which is
where the lock-outs came from. Those rounds are now verified or honestly undecided.

**What this table counts, precisely.** Of the rounds this pipeline actually ran, 40 and
71 respectively were patches a detector-based verifier would have accepted and
differential execution refutes. That is sound per round: each of them had passed the
compile, the tests and the Slither delta at the moment it was judged.

It is *not* the claim that a real `no_outer_loop` run ships exactly that many, and the
difference is worth stating because measuring it exposed the gap. On the 31-contract
reentrancy class the full system rejected 15 rounds on equivalence and `no_outer_loop`
shipped 14 refuted patches; on the 51 comparable contracts of `unchecked_low_level_calls`,
33 against 29. The shortfall sits on three contracts (`etherbank.sol`, `DrainMe`,
`daoPOLSKAtokens`), and the mechanism is the same on all three: both arms run the same
rounds, and `no_outer_loop` accepts every round the full system refuted -- but once it has
shipped a patch, its later rounds are judged against code that patch already changed, and
some of those verdicts come back *undecided* rather than refuted. Shipping a patch changes
what the next round sees.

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
| deterministic | 255 | 423 | **84** | **32.9%** | 73 |
| LLM | 506 | 135 | 67 | 13.2% | 56 |
<!-- END GENERATED: arms -->

<!-- BEGIN GENERATED: overlap -->
Verified sets: **56 in common**, 22 only the rule library, 4 only the model (`0x52d2e0f9`, `0x7541b76c`, `lotto`, `simple_suicide`).
<!-- END GENERATED: overlap -->

**Read the LLM column as approximate.** Two runs of one class on identical code at
temperature 0 gave 5 and 7 verified from 70 and 56 rounds -- the provider's sampling is
not reproducible and each different patch changes what the next round plans, so the
divergence compounds down the funnel. The deterministic arm is exactly reproducible and
is the load-bearing measurement; the LLM arm establishes the *shape* of the difference,
not its third significant figure.

How wide that is, measured: the full LLM arm on the reentrancy class, repeated on
identical code.

<!-- BEGIN GENERATED: llm_variance -->
*Not yet run.* Produce it with:

```bash
scripts/reproduce.py --only llm-rep1,llm-rep2,llm-rep3
```
<!-- END GENERATED: llm_variance -->

<!-- BEGIN GENERATED: rejections -->
| why a round was rejected | deterministic | LLM |
|---|---:|---:|
| no rule / no change | 423 | 135 |
| undecided (actor could not exploit the original) | 119 | 233 |
| refuted -- patch left the exploit open | 29 | 28 |
| refuted -- behaviour changed on honest input | 8 | 33 |
| refuted -- locked an honest caller out | 3 | 10 |
| rejected -- the patched contract does not compile | 12 | 129 |
<!-- END GENERATED: rejections -->

**The model's breadth is real.** No-ops fall from 423 to 135: a rule library cannot
anticipate the shapes real code takes, and eight hand-written rules leave 423 of 678 rounds
with nothing to apply.

**Its faithfulness is not.** 33 of 506 attempts — **6.5%** — changed observable behaviour
on honest input, against the rule library's 8 of 255, which is 3.1%; and a further 10 —
2.0%, against 3 — locked an honest caller out. Those patches compile and they silence the
detector. A system that verifies with a static analyser ships all forty-three. Both rates
are well down on October's (16.1% and 10.0%), and as RQ3 says that is the oracle refuting
fewer correct patches, not the model writing better ones.

**Survival rate is the metric that follows.** More attempts is not more repairs: the model
attempts 1.98x as often and repairs **25% fewer** — 55 against 73. A stronger model
raises the denominator; only a more faithful one raises the ratio. Reporting repair counts
hides this entirely.

**Correcting the direction of an earlier claim.** These same tables previously read "the
LLM earns its place, and narrowly", on a verified set that was a strict superset of the
rule library's. It is not, and the reversal is not the model getting worse: before
`select_target`, the subject of a repair was whichever contract happened to be declared
first in the file, and a model that rewrites the whole file sometimes repaired the right
one by accident. Pointed at the contract that actually ships, on 0.4.x code, its patches
are refuted more often than the rule library's narrow, conservative rewrites. What the
model still buys is reach — no-ops fall from 423 to 135 — and what it costs is a
benign-divergence rate twice as high, and three times as many lock-outs.

Four contracts only the model verifies, and one of them is an artefact: `0x52d2e0f9` the
rule library verified in 1054s in the validation run and lost here to the 1800s limit
(RQ1). The other three show what the breadth buys. `0x7541b76c` (U_BANK) is a contract the
deterministic CEI rule *declines* -- its state write sits inside the call's success branch,
so hoisting it would debit on a failed transfer -- and the model wrote a repair for a shape
a line-moving rule correctly refuses to touch. `simple_suicide` (anyone can destroy it) and
`lotto` (an unprotected payout) needed an owner check on a contract with no owner variable,
which the rule library declined to invent; the next rule batch adds one. The twenty-two the
rule library alone repairs are the other side of the same coin: a rule that fires is exact,
and a model that rewrites freely more often changes something it should not.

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

`refuted` is a patch the oracle disproved -- benign divergence or an exploit left open. `undecided` is a round that concluded nothing, which is infrastructure or actor blindness and must not be read as either.

| arm | planned | patched | verified | rounds | no-op | refuted | undecided |
|---|---:|---:|---:|---:|---:|---:|---:|
| `llm` | 29 | 25 | **25** | 112 | 21 | 3 | 39 |
| `raw_llm` | 29 | 25 | **25** | 112 | 2 | 5 | 45 |
| `self_refine` | 29 | 25 | **25** | 112 | 5 | 5 | 47 |

**What it cost.** Tokens are the whole spend of the arm, including `self_refine`'s critique and revision calls.

| arm | prompt | completion | USD | tokens / verified | USD / verified |
|---|---:|---:|---:|---:|---:|
| `llm` | 301,543 | 102,229 | n/a | 16,151 | n/a |
| `raw_llm` | 197,543 | 156,435 | n/a | 14,159 | n/a |
| `self_refine` | 970,717 | 338,376 | n/a | 52,364 | n/a |

- `raw_llm` verifies **exactly as many** as the full system. Read the cost row before calling that a tie, and the rounds column before calling it a wash -- two arms can agree on outcomes and disagree entirely on what they spent reaching them.
- `self_refine` verifies **exactly as many** as the full system. Read the cost row before calling that a tie, and the rounds column before calling it a wash -- two arms can agree on outcomes and disagree entirely on what they spent reaching them.
<!-- END GENERATED: rq4a -->

**On this class the system does not out-repair a plain prompt; the oracle does the work.**
All three arms verify the same 25 contracts. What differs is what they spend and how they
fail. A single unplanned prompt (`raw_llm`) is the cheapest per verified repair, 14,159
tokens against the full system's 16,151; self-refinement spends 52,364 -- three times as
much -- for the same 25. The full system's patches are refuted least (3 rounds, against 5
and 5) and leave fewest rounds undecided (39, against 45 and 47), and it no-ops more (21
against 2), because the plan names a pattern the model then declines rather than rewriting
freely. So the knowledge graph's contribution on reentrancy is fewer wrong patches, not more
right ones, and the repair count is set by the actors and the oracle that every arm shares.
That is the claim this chapter can support; that a planned, retrieval-guided model repairs
*more* is not, on this corpus.

## RQ4b — which components are load-bearing?

Each arm disables exactly one mechanism, holding corpus, pattern library, patcher and
compiler fixed. `--patcher deterministic`, so the table reproduces exactly; the LLM arm's
run-to-run variance is wider than most of the differences here.

**On the larger class the outer loop decides the result.** The same two arms over the
52-contract `unchecked_low_level_calls` class (51 comparable; one dropped for a wall-clock
timeout): `no_outer_loop` ships **22 patches the oracle refutes**, against the full
system's 38 repairs on that class.

**Where the outer loop's case now rests, and why it moved.** `no_outer_loop` accepts on
what prior work accepts on -- a clean compile, the author's tests, no new Slither finding.
On unchecked calls 22 of those acceptances are refuted by the full oracle, every one of
them compiling, passing the tests and satisfying the detector, and of the full system's
own 24 refutations on that class 19 are *vacuous*: behaviour-preserving, detector silent,
adversary still winning, refused only by the existential half of the obligation,
`∃x ∈ Adversarial. C(x) ≠ C'(x)`, which no prior repair system asserts.

On reentrancy the same arm ships **1** refuted patch, where October's measurement put it
at 14, and the full system refutes 2 rounds of its own against 15 then. That fall is the
oracle, not the patcher: most of October's reentrancy refutations were verdicts on correct
repairs -- the unchecked-call actor counting a call that paid no one as the exploit
(392059e), a test frame starved of gas by a precompile, a contract's own helper compared by
raw address (f7ffe36). With those gone this class mostly yields repairs that verify (24
contracts) or rounds no actor can judge (33). A detector-only verifier would have shipped
little that is wrong *here*; it would have shipped 22 wrong patches on the larger class.

**Two arms cannot say anything under this patcher, and the table says so rather than
scoring them zero.** `no_code_rag` removes an input the rule library never reads;
`no_symbolic` removes a tier that never fires on legacy code, because `symbolic_eligible`
excludes any function with an external call and the external call *is* the vulnerability
here. Both need a different patcher or a different corpus, not a different number.

**The planner is load-bearing.** `no_planner` selects 25 plans containing a
`CONFLICTS_WITH` pair and verifies **12** of the full system's 24 -- and the
twelve it loses are exactly the twelve `Collect`/`CashOut` functions RQ2's `vuln_first` arm
loses, by the same mechanism: the overflow guard is applied, the storage cache is applied
after it and rewrites the guard's own read to a value cached before the external call, and
under reentrancy the guard checks a stale balance. Two experiments, one on the planner and
one on composition order, fail the same repairs for the same reason. In October this arm
changed nothing, because the cache rewrote only scalars declared `uint256 public` and so
almost never applied; since it hoists mapping reads (d8bdd8c) the conflict the graph
records is one the patcher can actually commit.

**And one arm shifts the failure mode without shifting the outcome.** `no_constraints`
verifies the same 24 while converting 17 undecided rounds into refuted ones: patterns
proposed on functions that cannot host them produce patches an actor demonstrably
defeats. The `REQUIRES` filter does not decide what is repairable here; it decides how
many rounds are burned finding out.

<!-- BEGIN GENERATED: rq4 -->
Corpus fixed, pattern library fixed, patcher = `deterministic`, **31 contracts**. Each arm disables one mechanism and nothing else.

| arm | planned | attempts | verified | vs full | unsound | undecided | conflicts | disabled |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `full` | 29 | 68 | 24 | -- | -- | -- | -- | (nothing) |
| `no_code_rag` | 29 | 68 | 24 | ±0 | -- | -- | -- | code_rag |
| `no_constraints` | 29 | 66 | 24 | ±0 | -- | -- | -- | constraints |
| `no_outer_loop` | 29 | 68 | 29 | n/c | 1 | 34 | -- | outer_loop |
| `no_planner` | 29 | 62 | 12 | -12 | -- | -- | 25 | planner |
| `no_safety_edges` | 29 | 68 | 24 | ±0 | -- | -- | -- | safety_edges |
| `no_symbolic` | 29 | 68 | 24 | n/c | -- | -- | -- | symbolic |

`vs full` is the change in verified repairs against the complete system. `n/c` means **not comparable**: that arm checks less, so its `verified` column counts a weaker claim and the honest number is `unsound` instead -- patches it accepted that the full oracle **refutes**. `undecided` is held apart from that and never folded into it: those are patches the oracle could not judge, usually because no actor could exploit the original, and calling them refutations would let infrastructure failure inflate the finding.

* `no_code_rag`: **cannot differ under this patcher.** `DeterministicPatcher` ignores the `references` argument entirely -- it is a rule library, not a reader -- so removing the code layer removes an input nothing consumed. This arm needs `--patcher llm` to measure anything.
* `no_constraints`: same verified count, different work -- -2 attempted rounds; patcher no-op +17; equivalence: actor blind (undecided) -12; equivalence: exploit not closed +11; compile -3.
* `no_outer_loop`: shipped **1 patches the oracle refutes**. Every one compiles, passes the author's tests and satisfies Slither. A further 34 it accepted are undecided rather than wrong.
  * **1 are vacuous repairs** -- behaviour-preserving, detector silent, adversary still winning. Only the existential half of CONDITIONAL equivalence refuses these, and no prior repair system asserts it.
  * 0 changed observable behaviour on honest input, which the universal half catches.
* `no_planner`: selected **25 antagonistic plans** -- pattern pairs the graph joins with CONFLICTS_WITH. RQ2 shows one such pair ships a broken contract that every detector calls repaired.
* `no_planner`: **-12 verified** against the full system -- -6 attempted rounds; equivalence: exploit not closed +12; patcher no-op -8.
* `no_symbolic`: **cannot differ on this corpus.** The full system reached tier 3 on 0 accepted rounds, because `symbolic_eligible` admits only functions with no loop and no external call -- and the external call is the vulnerability for reentrancy and unchecked-call, which is most of this corpus. The arm is sound and the corpus cannot exercise it.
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
nothing.** Measured at threshold 3 on this class. The first run put `full` at **0
verified**, with 29 of 31 contracts producing no round at all: the exclusion cascaded --
the top repair tripped, the next was proposed in its place, failed, tripped too, until
retrieval returned nothing -- and it could not recover, because an excluded pattern is
never proposed, so never succeeds, so `record_success` never clears its streak. A circuit
breaker with no half-open state.

Both are fixed. The breaker now counts what it withholds and admits one trial every
`failure_trial_every` suppressions, and it refuses to empty the candidate set: when every
survivor is blacklisted, the least-discredited one goes through on trial.

**Re-measured on the final pipeline, the blacklist costs one repair on the rule library and
none on the model.** At threshold 3 on this class `full` verifies 23 against `no_feedback`'s
24 (the generated table below). The one contract it costs is `0x01f8c4e3` (PERSONAL_BANK):
`vuln.nonreentrant_guard` -- now a pattern the rule library can apply -- is the pattern
most often excluded, 42 times with 15 handed back, and on that contract the exclusion
withholds the repair the round needed.

**The coverage confound is closed, and with it most of what the blacklist used to cost.**
An earlier sweep put `full` at 16 against 22 and traced the losses to rule-library
coverage: excluding `vuln.cei_reorder` promoted `vuln.nonreentrant_guard`, which then had
no rule, so the round wrote nothing. Two changes remove that mechanism: the guard has a
rule now (a mutex modifier, 87ca2a0), and a rejected round is charged only to the patterns
the patcher actually applied, with a no-op charged to nothing (ecc1980).

**What used to cost repairs was the attribution, not the globality.** The
requirement-scoped key below is one breaker per pattern by construction -- a global
blacklist, as GasAgent's is -- and on October's pipeline it took the full system from 22
verified to 12. With attribution fixed it costs one repair, the same one the contextual key
costs. The earlier reading -- that globality is what destroys repairs, and that the
contextual design rests on that contrast -- does not survive: the ten were lost to failures
charged against patterns that had not been applied, which a global breaker accumulates
fastest. With honest attribution the two keys behave alike on this class, and the case for
the contextual key has to be made on another corpus or not at all.

**Under `--patcher llm` the price is zero.** The same two arms with the model, which will
attempt any pattern the planner selects (`rq4-feedback-llm/`), now on the final pipeline:

| arm | planned | attempts | verified | blacklisted | on trial |
|---|---:|---:|---:|---:|---:|
| `full` | 29 | 77 | **25** | 95 | 57 |
| `no_feedback` | 29 | 92 | **25** | -- | -- |

The two arms agree on every contract's stage, round count and accepted count, but they are
not the same run: relative to `no_feedback` the full system's rounds shift by *undecided
−18* and *no-op +15*, with single-round moves elsewhere. The mechanism stops proposing
patterns whose rounds keep ending undecided and spends nothing on them instead. **On this
class it buys no repairs and wastes fewer rounds** -- 77 attempts against 92.

Single run, and the LLM arm's run-to-run variance is wide (RQ4a): read the ±0 as "no
large effect in either direction", not as a measured zero.

<!-- BEGIN GENERATED: rq4_feedback -->
Corpus fixed, pattern library fixed, patcher = `deterministic`, **31 contracts**. Each arm disables one mechanism and nothing else. Contextual blacklist at threshold 3, context key `first_active`.

| arm | planned | attempts | verified | vs full | unsound | undecided | conflicts | blacklisted | on trial | disabled |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `full` | 29 | 58 | 23 | -- | -- | -- | -- | 74 | 26 | (nothing) |
| `no_feedback` | 29 | 68 | 24 | +1 | -- | -- | -- | -- | -- | feedback |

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
| `full` | 29 | 62 | 23 | -- | -- | -- | -- | 51 | 18 | (nothing) |
| `no_feedback` | 29 | 68 | 24 | +1 | -- | -- | -- | -- | -- | feedback |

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
| deterministic | 3 | 74 | 121 | 4.8 h | **238** | 0 | 0 | $0.0000 | **$0.0000** |
| LLM | 3 | 91 | 162 | 6.5 h | **415** | 4,166,069 | 74,394 | $0.5688 | **$0.0102** |
<!-- END GENERATED: cost -->

**The model costs 1.7x more wall clock per verified repair** — 415 s against 238 — and that
compounds the comparison above rather than restating it: it attempts 1.98x as often,
repairs 25% fewer, and each repair it does verify takes 1.7 times as long to obtain.

**The money is small and the ratio is not.** 4,166,069 tokens over the corpus cost
**$0.5688** at `gemini-flash-lite` list price — **$0.0102 and 74,394 tokens per verified
repair**, against a rule library that produces 73 for nothing. That is the reason to report
cost in tokens as well as dollars: the dollar amount is a property of this month's pricing on
the cheapest available model, and the token count is a property of the system.

`seconds` is awake time inside a worker rather than CPU time (since 8e5abbb a machine that
sleeps mid-run is not billed for it), and for the LLM arm much of it is spent waiting on
the API. Its median contract takes 91 s against the rule library's 74 s, and its mean
(162 s against 121 s) carries the tail: a handful of contracts retry against a rate limit
for minutes. For a cost question the tail is the bill, so both are reported. In October
the model's median contract was the faster one; the rule library has since gained rounds
(three more rules, and contracts it can now reach), which is where its median went, while
the model's rose with the longer prompts of the harder contracts it now attempts.

**How comparable the two rows are.** Both arms ran on the same pipeline revision
(316bb3ec) with the same settings, four contracts in parallel, and each artefact records
its `jobs`, configuration and toolchain. The LLM arm was assembled over several days with
`--resume` as the free-tier quota allowed, on that one revision throughout; its elapsed
time therefore includes no idle waiting between days, but it does include each day's
rate-limit retries, which a paid key would not incur.

## A note on the committed artefacts

Every artefact this chapter is generated from was measured on one pipeline revision
(316bb3ec), each stamped with its pipeline digest, configuration and toolchain, and
`scripts/results_table.py --check` refuses to pass while any of them disagrees with the
code or any document disagrees with them. An earlier version of this note recorded that
every artefact predated contract-scoped retrieval, and measured on the reentrancy class
that the change moved nothing but no-op counts; that caveat no longer applies -- contract-
scoped rounds are in every artefact, and the rule library now applies one of the three
contract-scoped patterns (`gas.immutable_or_constant`), which is where the five
optimisation-only verifications come from.

## Threats to validity

**The binding constraint is getting the actor to the bug, not the patcher and no longer
the actor.** 55 rounds are undecided because no actor robbed the original, so the honest
denominator for a repair-rate claim is *contracts whose exploit an actor can demonstrate*
rather than *contracts in the corpus*. But the actors reach **78%** of these contracts
when measured in isolation (RQ2b), against a 31% undecided rate in the pipeline — and the
two differ in how the finding is built and which contract is targeted, not in the actors.
The gap between them is where the remaining loss is. Most of this project's measured gains — 10 verified repairs
became 63 — came from actor synthesis, with **no change to patch generation at any
point**.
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
| `0x1` | 30 | 1 | 0 | 34 |
| `0x2` | 30 | 1 | 1 | 33 |
| `0x2a` | 30 | 1 | 1 | 33 |
| `0x3` | 30 | 1 | 0 | 34 |
| `0x4` | 30 | 1 | 2 | 32 |

Across 5 seeds `verified` ranges **30–30** and refutations **1–3**.
<!-- END GENERATED: seeds -->

Claims worth making are the ones that survive that range.

**An LLM is not deterministic even at temperature 0.** An earlier single-class pair
verified 6 and then 5.

**Two classes are structurally out of reach of a single-function patcher.**
`ether_lotto` decides its winner with `uint(sha3(block.timestamp)) % 2` and the adversary
chooses the timestamp; closing that needs entropy the attacker does not control —
commit-reveal, a VRF or an oracle — which spans several functions and at least two
transactions. Every patch confined to the function is vacuous, a detector accepts all of
them, and only running the attack refuses them.

**The corpus is 0.4.x.** Conclusions about repair difficulty may not transfer to modern
Solidity, where the compiler removes the arithmetic class outright.

**Every repair here rests on sampling, not proof.** The symbolic tier concluded on
**0** accepted rounds across both arms. That is structural rather than a solver budget:
`symbolic_eligible` admits a function only with no loop, no external call and at most
four repeated state reads, and for reentrancy and unchecked-call — 83 of the 143
contracts — the external call *is* the vulnerability. Tier 3 reaches the clean modern
contract it was demonstrated on (`bench/vault`, where its share is 1.0) and cannot reach
historically vulnerable legacy code. `no_symbolic` therefore cannot differ from the full
system on this corpus, which the RQ4b table states rather than scoring as a zero.

**The ablation table is one class, one patcher.** RQ4b runs on the 31-contract reentrancy
class with the rule library, because that arm reproduces exactly. Two of its seven arms
cannot say anything under that patcher by construction, and a third — `no_planner` —
fires 22 times without changing an outcome, because the patcher never applies the pattern
the planner should have dropped. What generalises from it is RQ3, which asks the same
question of both patchers over all 143 contracts and answers it the same way.
