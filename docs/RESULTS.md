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
  rules for **8 of the pattern library's 16 patterns** (`cei_reorder`,
  `nonreentrant_guard`, `check_return_value`, `explicit_overflow_check`,
  `access_control_modifier`, `storage_to_memory_cache`, `cached_array_length`,
  `immutable_or_constant`), so a round that selects any of the other eight can only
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
discovered 143 -> parsed 140 -> compiled 139 -> planned 129 -> patched 64 -> verified 64
```
<!-- END GENERATED: funnel -->

**64 repairs, every one with its exploit demonstrated against the original and then
demonstrably blocked.** All at tier T2 (differential fuzzing).

The funnel losses before `planned` are worth stating plainly, and most of them are the
tool's, not the corpus's. 3 contracts Slither cannot parse and 1 that no installed compiler
accepts are third-party limits. Of the 10 that compile but never reach a plan, only 1 has no
pattern whose preconditions hold; the other 9 are SolSmith's own measurement failing before
any patch is tried -- 3 where `forge snapshot` writes no file, 3 where the harness's own
compilation fails, 2 timeouts, and 1 gas probe that does not build. Reporting only
"64 of 143" would hide both: the parser limits are not the patcher's, and the nine harness
failures are work still to do.

<!-- BEGIN GENERATED: per_class -->
| class | n | planned | verified | rate |
|---|---:|---:|---:|---:|
| `unchecked_low_level_calls` | 52 | 46 | 29 | **56%** |
| `reentrancy` | 31 | 28 | 22 | **71%** |
| `access_control` | 18 | 17 | 8 | **44%** |
| `arithmetic` | 15 | 14 | 5 | **33%** |
| `bad_randomness` | 8 | 8 | 0 | 0% |
| `denial_of_service` | 6 | 5 | 0 | 0% |
| `front_running` | 4 | 4 | 0 | 0% |
| `other` | 3 | 3 | 0 | 0% |
| `short_addresses` | 1 | 1 | 0 | 0% |
| `time_manipulation` | 5 | 3 | 0 | 0% |
<!-- END GENERATED: per_class -->

### Gas on the benchmark

A repair is allowed to cost gas and an optimisation is not, so the two are reported apart:
over each arm's verified contracts, how many saved runtime gas and how many paid for their
repair, each by median. Until 2026-10-13 this table could not exist -- the gas probe for a
contract too old for forge-std kept deploying the pre-patch bytecode, and every legacy
contract read +0. A probe that hit the block gas limit on some fuzzed input measures the
limit, not the patch, and is counted as *exhausted*.

<!-- BEGIN GENERATED: gas -->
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
*Not yet run.* This section is generated from `rq2-corpus.json`, which does not exist in this checkout. Produce it with:

```bash
.venv/bin/python scripts/run_rq2_corpus.py --jobs 4 --out rq2-corpus.json
```
<!-- END GENERATED: rq2_corpus -->

## RQ3 — what a detector-based verifier would have shipped

The same question RQ4b's `no_outer_loop` arm answers on one class, asked of the whole
corpus and both patchers — and answerable from the committed artefacts without a second
run. Equivalence is checked *after* the compile, the author's tests and the Slither
delta, so a round rejected on equivalence grounds had already passed everything prior
work checks. It is a patch such a system ships.

<!-- BEGIN GENERATED: blindness -->
| arm | patches a detector-only verifier ships | of those, refuted | vacuous | benign divergence | lock-out |
|---|---:|---:|---:|---:|---:|
| deterministic | 202 | **68** (34%) | 48 | 7 | 13 |
| LLM | 348 | **174** (50%) | 54 | 74 | 46 |
<!-- END GENERATED: blindness -->

**The two patchers fail in opposite directions, and only one direction is catchable by
anything short of the existential obligation.** The rule library's refutable patches are
mostly *vacuous* — 48 of 68 — because a line-moving rule writes something syntactically
correct that fails to close the hole. The model's mostly harm honest users — 74 benign
divergences and 46 lock-outs, 120 of 174 — because a model rewrites boldly, changes what
honest users see, and often adds a guard that refuses them outright. A prior system could in
principle catch the benign divergences with a differential test suite over benign inputs,
but not the lock-outs, which pass a one-directional benign check by construction; and
nothing but running the attack catches the vacuous repairs.

So the case for the outer loop is not the same case for both patchers. Against a rule
library it is mostly the existential half. Against a model it is mostly the universal half
and the ordinary-user probe, with a further 54 vacuous repairs that only the existential
half reaches.

**What this table counts, precisely.** Of the rounds this pipeline actually ran, 68 and
174 respectively were patches a detector-based verifier would have accepted and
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
| deterministic | 212 | 413 | **64** | **30.2%** | 64 |
| LLM | 460 | 126 | 41 | 8.9% | 41 |
<!-- END GENERATED: arms -->

<!-- BEGIN GENERATED: overlap -->
Verified sets: **39 in common**, 25 only the rule library, 2 only the model (`0x7541b76c`, `simple_suicide`).
<!-- END GENERATED: overlap -->

**Read the LLM column as approximate.** Two runs of one class on identical code at
temperature 0 gave 5 and 7 verified from 70 and 56 rounds -- the provider's sampling is
not reproducible and each different patch changes what the next round plans, so the
divergence compounds down the funnel. The deterministic arm is exactly reproducible and
is the load-bearing measurement; the LLM arm establishes the *shape* of the difference,
not its third significant figure.

<!-- BEGIN GENERATED: rejections -->
| why a round was rejected | deterministic | LLM |
|---|---:|---:|
| no rule / no change | 413 | 126 |
| undecided (actor could not exploit the original) | 70 | 132 |
| refuted -- patch left the exploit open | 48 | 54 |
| refuted -- behaviour changed on honest input | 7 | 74 |
| refuted -- locked an honest caller out | 13 | 46 |
| rejected -- the patched contract does not compile | 10 | 103 |
<!-- END GENERATED: rejections -->

**The model's breadth is real.** No-ops fall from 413 to 126: a rule library cannot
anticipate the shapes real code takes, and five hand-written rules leave 413 of 625 rounds
with nothing to apply.

**Its faithfulness is not.** 74 of 460 attempts — **16.1%** — changed observable behaviour
on honest input, against the rule library's 7 of 212, which is 3.3%; and a further 46 —
10.0%, against 13 — locked an honest caller out. Those patches compile and they silence the
detector. A system that verifies with a static analyser ships all hundred and twenty.

**Survival rate is the metric that follows.** More attempts is not more repairs: the model
attempts 2.17x as often and verifies **36% fewer** — 41 against 64. A stronger model
raises the denominator; only a more faithful one raises the ratio. Reporting repair counts
hides this entirely.

**Correcting the direction of an earlier claim.** These same tables previously read "the
LLM earns its place, and narrowly", on a verified set that was a strict superset of the
rule library's. It is not, and the reversal is not the model getting worse: before
`select_target`, the subject of a repair was whichever contract happened to be declared
first in the file, and a model that rewrites the whole file sometimes repaired the right
one by accident. Pointed at the contract that actually ships, on 0.4.x code, its patches
are refuted more often than the rule library's narrow, conservative rewrites. What the
model still buys is reach — no-ops fall from 413 to 126 — and what it costs is a
benign-divergence rate nearly five times higher, and three and a half times as many lock-outs.

The two contracts only the model repairs are worth naming, because they show what the
breadth buys. `0x7541b76c` (U_BANK) is a contract the deterministic CEI rule *declines*
outright — its state write sits inside the call's success branch, so hoisting it would
debit on a failed transfer — and the model wrote a repair for a shape a line-moving rule
correctly refuses to touch. The twenty-five the rule library alone repairs are the other side
of the same coin: a rule that fires is exact, and a model that rewrites freely more often
changes something it should not.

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
| `llm` | 28 | 23 | **23** | 98 | 13 | 31 | 4 |
| `raw_llm` | 28 | 23 | **23** | 98 | 2 | 34 | 21 |
| `self_refine` | 26 | 22 | **22** | 92 | 5 | 27 | 15 |

**What it cost.** Tokens are the whole spend of the arm, including `self_refine`'s critique and revision calls.

| arm | prompt | completion | USD | tokens / verified | USD / verified |
|---|---:|---:|---:|---:|---:|
| `llm` | 144,418 | 58,546 | n/a | 8,825 | n/a |
| `raw_llm` | 55,023 | 45,882 | n/a | 4,387 | n/a |
| `self_refine` | 194,320 | 66,550 | n/a | 11,858 | n/a |

- `raw_llm` verifies **exactly as many** as the full system. Read the cost row before calling that a tie, and the rounds column before calling it a wash -- two arms can agree on outcomes and disagree entirely on what they spent reaching them.
- The full system verifies **1 more** than `self_refine` on the same 31 contracts.
<!-- END GENERATED: rq4a -->

## RQ4b — which components are load-bearing?

Each arm disables exactly one mechanism, holding corpus, pattern library, patcher and
compiler fixed. `--patcher deterministic`, so the table reproduces exactly; the LLM arm's
run-to-run variance is wider than most of the differences here.

**Confirmed on a second, larger class.** The same two arms over the 52-contract
`unchecked_low_level_calls` class (51 comparable; one dropped for a wall-clock timeout):
`no_outer_loop` ships **29 patches the oracle refutes** against the full system's 28
verified. The finding is not a property of the reentrancy class.

**One arm carries the result.** `no_outer_loop` accepts on what prior work accepts on —
a clean compile, the author's tests, no new Slither finding — and **14 of its
acceptances are refuted by the full oracle**. Every one of those fourteen compiles,
passes the tests, and satisfies the detector. That is the correctness guarantee a
detector-based verifier offers, priced on 31 contracts nobody chose, and it is RQ3's
question answered against this system's own output.

**Most of them are vacuous repairs**, and that is the number this thesis exists to
produce. Of the 15 rounds the full oracle refuted on this class, 12 were
behaviour-preserving with the detector silent and the adversary still draining the
contract — so every check short of running the attack passes them. Only the existential
half of the obligation, `∃x ∈ Adversarial. C(x) ≠ C'(x)`, refuses them, and no prior
repair system asserts it. The remaining three changed observable behaviour on honest
input, which the universal half catches and which a sufficiently careful prior system
could also have caught.

Those are the full system's own refutations, not a split of `no_outer_loop`'s fourteen.
The split used to be reconstructed from the identity that a round the full system rejects
on equivalence *is* a round this arm ships, and `run_ablation.py` checks that identity
before reporting it. On the final pipeline it fails by one round (see RQ3), so the
generated table below declines to split, and says so.

**Two arms cannot say anything under this patcher, and the table says so rather than
scoring them zero.** `no_code_rag` removes an input the rule library never reads;
`no_symbolic` removes a tier that never fires on legacy code, because `symbolic_eligible`
excludes any function with an external call and the external call *is* the vulnerability
here. Both need a different patcher or a different corpus, not a different number.

**One arm fires without biting, which is worth more than a null.** `no_planner` selects
23 plans containing a `CONFLICTS_WITH` pair and changes no outcome at all, contract for
contract. The reason is the patcher, not the edges: `gas.storage_to_memory_cache` — the
gas half of the pair — rewrites only 2 of the class's 156 functions, so the pattern the
planner should have dropped was never applied anyway. RQ2 is where a patcher *can* act on
both halves, and there the same pair ships a broken contract that every arm's detector
calls repaired. Read together, the two say the mechanism is necessary and that this
corpus and this patcher cannot demonstrate it.

**And one arm shifts the failure mode without shifting the outcome.** `no_constraints`
verifies the same 22 while converting 17 undecided rounds into refuted ones: patterns
proposed on functions that cannot host them produce patches an actor demonstrably
defeats. The `REQUIRES` filter does not decide what is repairable here; it decides how
many rounds are burned finding out.

<!-- BEGIN GENERATED: rq4 -->
Corpus fixed, pattern library fixed, patcher = `deterministic`, **31 contracts**. Each arm disables one mechanism and nothing else.

| arm | planned | attempts | verified | vs full | unsound | undecided | conflicts | disabled |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `full` | 28 | 55 | 22 | -- | -- | -- | -- | (nothing) |
| `no_code_rag` | 28 | 55 | 22 | ±0 | -- | -- | -- | code_rag |
| `no_constraints` | 28 | 56 | 22 | ±0 | -- | -- | -- | constraints |
| `no_outer_loop` | 28 | 55 | 28 | n/c | 15 | 18 | -- | outer_loop |
| `no_planner` | 28 | 55 | 22 | ±0 | -- | -- | 23 | planner |
| `no_safety_edges` | 28 | 55 | 22 | ±0 | -- | -- | -- | safety_edges |
| `no_symbolic` | 28 | 55 | 22 | n/c | -- | -- | -- | symbolic |

`vs full` is the change in verified repairs against the complete system. `n/c` means **not comparable**: that arm checks less, so its `verified` column counts a weaker claim and the honest number is `unsound` instead -- patches it accepted that the full oracle **refutes**. `undecided` is held apart from that and never folded into it: those are patches the oracle could not judge, usually because no actor could exploit the original, and calling them refutations would let infrastructure failure inflate the finding.

* `no_code_rag`: **cannot differ under this patcher.** `DeterministicPatcher` ignores the `references` argument entirely -- it is a rule library, not a reader -- so removing the code layer removes an input nothing consumed. This arm needs `--patcher llm` to measure anything.
* `no_constraints`: same verified count, different work -- +1 attempted rounds; equivalence: actor blind (undecided) -17; equivalence: exploit not closed +17; patcher no-op +14.
* `no_outer_loop`: shipped **15 patches the oracle refutes**. Every one compiles, passes the author's tests and satisfies Slither. A further 18 it accepted are undecided rather than wrong.
  * **12 are vacuous repairs** -- behaviour-preserving, detector silent, adversary still winning. Only the existential half of CONDITIONAL equivalence refuses these, and no prior repair system asserts it.
  * 3 changed observable behaviour on honest input, which the universal half catches.
* `no_planner`: selected **23 antagonistic plans** -- pattern pairs the graph joins with CONFLICTS_WITH. RQ2 shows one such pair ships a broken contract that every detector calls repaired.
* `no_planner`: same verified count, different work -- patcher no-op -13.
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

**Re-measured on the final pipeline, `full` and `no_feedback` both verify 22** (the
generated table below): 117 pattern-rounds excluded, 72 handed back, and every contract's
stage, round count and accepted count identical between the two arms. What moves is the
work. Relative to `no_feedback` the full system has 9 fewer rounds refuted for leaving the
exploit open and 2 fewer for benign divergence, paid for with 7 more no-ops and 4 more
undecided rounds -- it stops proposing patches the oracle would refute, and buys no repairs
by doing so.

**An earlier figure of six repairs lost does not reproduce.** The same sweep, run before
the fuzzer was seeded and pinned to one thread, put `full` at 16 against 22, and six
contracts were traced to rule-library coverage: the library then implemented 5 of 16
patterns, so excluding `vuln.cei_reorder` promoted `vuln.nonreentrant_guard`, which had no
rule, and the round wrote nothing. That run records its pipeline digest (`ff9574452cfb4b47`) but
predates recording the configuration, and several pipeline changes separate it from the
final one, so the difference cannot be pinned on any single change. The coverage
mechanism is real and still visible below -- `vuln.cei_reorder` is excluded 6x --
but on the final pipeline it costs no contract. Read the six as superseded, not as a
second measurement.

**What does cost repairs is making the blacklist global.** The requirement-scoped key
below is one breaker per pattern by construction, and at the same threshold it takes the
full system from 22 verified to 12. That is the contrast the mechanism's design rests on:
GasAgent's blacklist is global, and the global version of this one is the version that
destroys repairs.

**Re-run with a patcher that has no coverage gap, and the price is zero.** The same two
arms under `--patcher llm`, which will attempt any pattern the planner selects
(`rq4-feedback-llm/`). These two ran on an earlier pipeline, digest
`39caf1ccb9e5e5ce`; with RQ4a's baseline comparison they are the two experiments not yet
re-measured on the final one:

| arm | planned | attempts | verified | blacklisted | on trial |
|---|---:|---:|---:|---:|---:|
| `full` | 28 | 78 | **23** | 125 | 69 |
| `no_feedback` | 28 | 88 | **23** | -- | -- |

The exclusion fires hard -- 125 pattern-rounds removed, 69 handed back, of which 21 were
the floor catching a cascade and 48 were the periodic trial -- and costs nothing. The
coverage confound the earlier rule-library run blamed for its lost repairs has nothing to
act on here, and nothing is lost.

**It is not a null, though, and the artefact now says why.** The two arms agree on every
contract's stage, round count and accepted count, so a `verified` comparison reads ±0 --
but they are not the same run. Relative to `no_feedback`, the full system's rounds shift
by *benign divergence −13*, *exploit not closed −3*, *undecided +9*, *no-op +10*. The
mechanism suppresses sixteen rounds that would have produced a patch the oracle refutes,
and converts them into rounds that produce nothing. **On this class it buys no repairs
and wastes fewer.** Whether that is worth a round is a design question; that it is
happening at all was invisible until `identical_to` started comparing rejection reasons,
having previously reported these two arms as byte-identical.

What it excluded is also now on the record, and it is the patterns the rule library could
not have applied anyway -- `vuln.nonreentrant_guard` 35x, `vuln.access_control_modifier`
34x, `gas.short_circuit_ordering` 26x -- which is the same fact from the other side.

Single run, and the LLM arm's run-to-run variance is wide (RQ4a): read the ±0 as "no
large effect in either direction", not as a measured zero.

<!-- BEGIN GENERATED: rq4_feedback -->
Corpus fixed, pattern library fixed, patcher = `deterministic`, **31 contracts**. Each arm disables one mechanism and nothing else. Contextual blacklist at threshold 3, context key `first_active`.

| arm | planned | attempts | verified | vs full | unsound | undecided | conflicts | blacklisted | on trial | disabled |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `full` | 28 | 48 | 22 | -- | -- | -- | -- | 117 | 72 | (nothing) |
| `no_feedback` | 28 | 55 | 22 | ±0 | -- | -- | -- | -- | -- | feedback |

**What `full` excluded**, most often first:

* `vuln.access_control_modifier` — excluded 33x, handed back 17x
* `vuln.explicit_overflow_check` — excluded 29x, handed back 12x
* `vuln.nonreentrant_guard` — excluded 24x, handed back 8x
* `gas.short_circuit_ordering` — excluded 23x, handed back 14x
* `vuln.cei_reorder` — excluded 6x, handed back 2x
* `vuln.unguarded_initializer` — excluded 2x, handed back 6x

Of 72 trial admissions, **26 were the floor** — every candidate blacklisted, the least-discredited one let through — and 46 were the periodic trial. A high floor share means the cascade is still happening and is being caught rather than prevented.

`on trial` counts the other half of the same mechanism: pattern-rounds an open breaker withheld and then handed back, either on its periodic trial or because excluding it would have left the candidate set empty. The two columns only mean something together. The floor exists because the exclusion cascaded to nothing -- 22 verified repairs to 0 -- and that same floor is what could make the exclusion decorative, so an arm with `blacklisted` high and `on trial` equally high has not excluded anything; it has taken a round to arrive where it started.

`blacklisted` counts pattern-rounds the contextual blacklist excluded outright, as opposed to merely discounting. It is there so a null can be read: this arm returned a result identical to the full system twice, and neither artefact could say whether the mechanism had fired and changed nothing or had never fired at all. `--` on `no_feedback` is the mechanism correctly switched off; `--` on `full` means no pattern reached the threshold, which is a finding about the threshold rather than about feedback.


`vs full` is the change in verified repairs against the complete system. `n/c` means **not comparable**: that arm checks less, so its `verified` column counts a weaker claim and the honest number is `unsound` instead -- patches it accepted that the full oracle **refutes**. `undecided` is held apart from that and never folded into it: those are patches the oracle could not judge, usually because no actor could exploit the original, and calling them refutations would let infrastructure failure inflate the finding.

* `no_feedback`: **same verified count, different work.** The two arms agree on every contract's stage, round count and accepted count, so the mechanism costs nothing -- but they are not the same run: relative to `no_feedback`, the full system's rounds shift by equivalence: actor blind (undecided) +4; equivalence: benign divergence -2; equivalence: exploit not closed -9; patcher no-op +7. 2 passes per arm with a graph attached, `FAILED_IN` and `Instance` wiped between arms.
  * **The exclusion fired and cost nothing.** 117 pattern-rounds excluded outright and 72 handed back (26 by the floor, 46 on the periodic trial), for no change in verified repairs. Under a patcher that can attempt any pattern, that is the mechanism's honest price: it neither pays nor costs.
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
| `full` | 28 | 33 | 12 | -- | -- | -- | -- | 200 | 93 | (nothing) |
| `no_feedback` | 28 | 55 | 22 | +10 | -- | -- | -- | -- | -- | feedback |

**What `full` excluded**, most often first:

* `gas.short_circuit_ordering` — excluded 61x, handed back 24x
* `vuln.nonreentrant_guard` — excluded 36x, handed back 12x
* `vuln.access_control_modifier` — excluded 35x, handed back 12x
* `vuln.explicit_overflow_check` — excluded 33x, handed back 15x
* `gas.storage_to_memory_cache` — excluded 18x, handed back 6x
* `vuln.cei_reorder` — excluded 9x, handed back 3x

Of 93 trial admissions, **20 were the floor** — every candidate blacklisted, the least-discredited one let through — and 73 were the periodic trial. A high floor share means the cascade is still happening and is being caught rather than prevented.

`on trial` counts the other half of the same mechanism: pattern-rounds an open breaker withheld and then handed back, either on its periodic trial or because excluding it would have left the candidate set empty. The two columns only mean something together. The floor exists because the exclusion cascaded to nothing -- 22 verified repairs to 0 -- and that same floor is what could make the exclusion decorative, so an arm with `blacklisted` high and `on trial` equally high has not excluded anything; it has taken a round to arrive where it started.

`blacklisted` counts pattern-rounds the contextual blacklist excluded outright, as opposed to merely discounting. It is there so a null can be read: this arm returned a result identical to the full system twice, and neither artefact could say whether the mechanism had fired and changed nothing or had never fired at all. `--` on `no_feedback` is the mechanism correctly switched off; `--` on `full` means no pattern reached the threshold, which is a finding about the threshold rather than about feedback.


`vs full` is the change in verified repairs against the complete system. `n/c` means **not comparable**: that arm checks less, so its `verified` column counts a weaker claim and the honest number is `unsound` instead -- patches it accepted that the full oracle **refutes**. `undecided` is held apart from that and never folded into it: those are patches the oracle could not judge, usually because no actor could exploit the original, and calling them refutations would let infrastructure failure inflate the finding.

* `no_feedback`: **+10 verified** against the full system, over 2 passes with a graph attached.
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
| deterministic | 3 | 74 | 115 | 4.6 h | **257** | 0 | 0 | $0.0000 | **$0.0000** |
| LLM | 3 | 61 | 140 | 5.5 h | **487** | 3,784,153 | 92,296 | $0.5105 | **$0.0125** |
<!-- END GENERATED: cost -->

**The model costs 1.9x more wall clock per verified repair** — 487 s against 257 — and that
compounds the comparison above rather than restating it: it attempts 2.17x as often,
verifies 36% fewer, and each repair it does verify takes nearly twice as long to obtain.

**The money is small and the ratio is not.** 3,784,153 tokens over the corpus cost
**$0.5105** at `gemini-flash-lite` list price — **$0.0125 and 92,296 tokens per verified
repair**, against a rule library that produces 64 for nothing. That is the reason to report
cost in tokens as well as dollars: the dollar amount is a property of this month's pricing on
the cheapest available model, and the token count is a property of the system.

`seconds` is elapsed time inside a worker rather than CPU time, and for the LLM arm much of
it is spent waiting on the API — which is why its median contract (61 s) is *faster* than
the rule library's (74 s) while its mean (140 s against 115 s) carries the tail. A handful
of contracts retry against a rate limit for minutes. For a cost question the tail is the
bill, so both are reported.

**How comparable the two rows are.** Both arms ran on the same pipeline revision
(94025a55) with the same settings, four contracts in parallel, and each artefact records
its `jobs`, configuration and toolchain. The LLM arm was assembled over several days with
`--resume` as the free-tier quota allowed, on that one revision throughout; its elapsed
time therefore includes no idle waiting between days, but it does include each day's
rate-limit retries, which a paid key would not incur.

## A note on the committed artefacts

Every artefact in this repository predates one pipeline change: `optimise` now also
retrieves CONTRACT-scoped patterns, which it never did before (docs/BUILD_ORDER.md).
What that moves was measured rather than assumed, by re-running the reentrancy class
either side of the change:

| | before | after |
|---|---:|---:|
| funnel, every stage | 31/29/29/29/22/22 | **identical** |
| verified, exploits closed, findings resolved | 22 / 22 / 5 | **identical** |
| every equivalence rejection bucket | 17 / 10 / 3 | **identical** |
| `patcher no-op` | 33 | **47** |

The deterministic patcher carries no rule for any of the three contract-scoped patterns,
so each new round is a no-op: `rounds` and `patcher no-op` rise together and
`attempts = rounds - no-op` does not move. Verified counts and survival rates are
therefore unaffected, and the only stale figure anywhere in this chapter is a raw no-op
count that is not quoted in any claim.

The LLM arm cannot be re-run without API quota, which is exactly why this was worth
measuring instead of assuming: had the change moved `attempts`, the two arms of RQ4a
would no longer be comparable and the table could not have been left standing.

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
| `0x1` | 22 | 12 | 3 | 18 |
| `0x2` | 22 | 12 | 3 | 18 |
| `0x2a` | 22 | 12 | 3 | 18 |
| `0x3` | 22 | 12 | 3 | 18 |
| `0x4` | 22 | 12 | 3 | 18 |

Across 5 seeds `verified` ranges **22–22** and refutations **15–15**.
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
