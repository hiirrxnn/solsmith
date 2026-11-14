# Build order

Ordered so that something measurable exists at the end of every step. Do not skip step 2
— without a measurement harness the graph fills with unverified numbers and everything
downstream inherits the error.

### 1. Corpus and toolchain  *(week 1–3)*  — **toolchain DONE**
Etherscan verified contracts or Smart Contract Sanctuary for the KG code layer.
`solc-select` for multi-version compilation. Pin one solc line (0.8.20) for the primary
experiments and treat cross-version behaviour as a secondary study.

### 2. Measurement harness  *(week 3–5)*  — **DONE, validated**
`scripts/validate_measurement.py` reproduces a hand-applied storage-caching saving on
`bench/vault` (runtime −188, deployment +400) and asserts each directional prediction.
Four silent measurement bugs found in the process are recorded in the README. The
original text follows.

`forge snapshot` wrappers, deployment **and** runtime gas, on a corpus that already ships
Foundry tests. Validate by reproducing a known optimization's saving by hand before
trusting any automated number.

**Eval-set constraint, decided now, not later:** the benchmark must be drawn from repos
with existing test suites (OpenZeppelin, Solmate, Uniswap/Aave forks). No tests, no
correctness oracle, no result. GasAgent's public 100-contract set gives the head-to-head
comparison; that set has no tests, so it supports gas comparison only and equivalence
must fall back to generated harnesses.

### 3. `FunctionFacts` extraction  *(week 5–7)*  — **DONE**
Populate every field in `solsmith/retrieval/constraints.py::FunctionFacts` from the
Slither IR. Most map to summary properties already collected in `kg/extract.py`. Three
need CFG-order inspection: `bounded_loop_counter`, `state_write_after_call`,
`packable_structs`. Test each evaluator against hand-labelled fixtures.

### 3b. ESS calibration  *(week 7)*  — **DONE**
`scripts/calibrate_ess.py` measures each gas pattern in isolation and writes priors to
`.ess-priors.json` (and to the graph with `--neo4j`). On `Vault.ratio` the planner's
objective goes from flat in alpha to rising monotonically with it. Original note follows.

Cold start is real: with no evidence, every gas pattern scores zero and the planner picks
repairs at every α. Run each pattern in isolation over a small calibration corpus and load
the measured medians as seed priors before the main experiments.

### 4. KG population and retrieval  *(week 7–10)*  — **DONE**
Neo4j holds 16 patterns, 21 preconditions, 6 properties and 1,819 `Function` nodes
with GUF and clone groups; SCPatcher's k-NN + three-stage rerank runs over them.
Tier 3 symbolic equivalence is also live, via halmos over the harness's `check_*`
functions -- `t3_share = 1.0` **on `bench/vault`**, which is where that was measured.

Stating it without the population overstated it. On SmartBugs `t3_share` is **0**: all 87
accepted rounds across both arms are `T2_FUZZ`, and the cause is structural rather than a
solver budget. `symbolic_eligible` admits a function only if it has no loop, no external
call and at most four repeated state reads -- and for reentrancy and unchecked-call, the
two classes that are 83 of the 143 contracts, the external call *is* the vulnerability.
So the proof tier is reachable on the clean modern contract it was demonstrated on and
unreachable on the historically vulnerable code the thesis measures. That belongs in
Threats to Validity, which already promised to "report the T3 share honestly; it will be
small" -- it is zero. Original note follows.

Load the seed library, run constrained retrieval over the corpus, and inspect the
exclusion reasons by hand on ~50 functions. Precision of the `REQUIRES` filter is
measurable here on its own, before any LLM is involved — a good early result.

### 5. Harness synthesis  *(week 10–13)*  — **DONE**
ABI-driven enumeration of fuzzable entrypoints and attacker-subclass selection keyed off
the Slither detector, in `verify/harness_gen.py`. All four actor classes are present
(reentrancy, access control, unchecked call, weak randomness); only reentrancy has been
exercised against a real exploit so far.

### 6. Dual loop end to end  *(week 13–16)*  — **DONE**
`build_dual_loop` runs over `bench/vault`, single-pattern plans, JOR 1.0. Both items
once listed here as still to do are done: the real LLM patcher is the `llm` arm of every
corpus table, and plans carry several patterns -- `Vault.withdraw()` is planned as
`vuln.cei_reorder, vuln.access_control_modifier` in the demo. The experiments run through
`optimise()` rather than this LangGraph loop, which is kept as the reference
implementation of the dual-loop design.

### 7. Evidence feedback  *(week 16–18)*  — **mechanism working, now reachable from the corpus**

Correction to the note below: the mechanism ran only in the LangGraph dual loop, which no
experiment drives. `optimise` -- the entry point every corpus run uses -- called
`feed_evidence` on success and never `record_failure` on rejection, so every number in
docs/EXPERIMENTS.md was produced by a system that learned in one direction only and whose
contextual blacklist could not fire. Both directions now run from `optimise`, gated by
the `no_feedback` ablation. Convergence is still unmeasured; it needs Neo4j and two
passes over one corpus.

`record_failure` runs live: two `PATCH_VACUOUS` rounds on `gas.short_circuit_ordering`
produced a `FAILED_IN` edge with count 2, and `failure_penalty` returns 0.333 in that
precondition context while returning 1.0 in a different one — contextual, not global,
which is the distinction from GasAgent's flat blacklist.

**Measured, and it took three attempts to get an honest answer.** The `no_feedback` arm
ran for the first time on 2026-09-10 (two graph-warmed passes per arm over the 31-contract
reentrancy class, `FAILED_IN` and `Instance` wiped between arms) and returned a result
byte-identical to the full system — same stage, round count and rejection reason on every
contract.

1. **The first null was a wiring defect.** `failure_penalty` was multiplied into
   `ScoredPattern.score`, and `PatchPlanner._value` — the MWIS objective that actually
   selects the plan — sums `gas_component` and `security_component` and never reads
   `score`. A 95%-penalised pattern and a clean one both valued 0.45. Fixed by carrying
   `penalty` on `ScoredPattern`.

2. **The second null was a range problem**, and pricing it is the reportable finding.
   Injecting a penalty of 0.02 flips all 12 of the class's conflicting rounds, so the
   mechanism is capable of changing a plan. Binary search puts the flip threshold at
   **0.0244** — under `1/(1+n)` that is **40 failures** of one pattern in one context,
   where two passes accumulate at most **18**. The 0.0244 is not arbitrary: it is
   `_normalise_gas(121.99)`, the normalised measured saving of the gas pattern the repair
   competes with, and the ordering inverts exactly where `0.5·0.9·penalty < 0.5·0.0244`.

   **That threshold moved on 2026-09-21, and the conclusion softens with it.** Syncing the
   priors from the graph took `gas.storage_to_memory_cache` from 3 measurements to 9, and
   its normalised score from 0.0244 to **0.0405**. The same arithmetic now puts the flip at
   **21 failures** rather than 40, against the 18 that two passes accumulate. The margin
   goes from 2.2x out of reach to 1.17x — close enough that a third pass, or a corpus with
   one more conflicting contract, would cross it.

   Which is worth saying plainly: the original finding was "the discount is real and out of
   range", and it was measured against the evidence available at the time. Better evidence
   for the *gas* side of the conflict, not any change to the discount, is what moved it.
   The mechanism did not improve; the number it competes against did.

3. **The fix is the half the mechanism never had.** A blacklist excludes; this one only
   discounted, and provably could not exclude. So the retriever gained a stage between
   the safety exclusion and evidence ranking, which drops a pattern outright once it has
   failed enough times here, and records that in `excluded` with the count and the
   context.

   Excluding on the cumulative count would have been a one-way ratchet. Nothing credited
   a pattern for working, so any fixed threshold eventually removes one that succeeds
   nine times in ten: `vuln.cei_reorder` accrues ≈0.29 failures per contract on this
   corpus and would cross a threshold of three around the tenth, taking the principal
   reentrancy repair out of the rest of the class and reporting the loss as a funnel
   result. So the two decisions read two numbers — `count`, cumulative, drives the soft
   discount and leaves every figure above interpretable; `streak`, consecutive failures
   since the last success, drives the exclusion. The intent was a circuit breaker rather
   than a sentence — contextual and recoverable, against GasAgent's flat, global and
   permanent one. **Point 4 below measures that intent and finds it unmet**: an excluded
   pattern is never proposed, so it never succeeds, so the streak never clears.

Two comfortable explanations for the null were written down before the right one and both
died on counting — "the planner usually has only one candidate" (94% of rounds have ≥2)
and "the planner takes every candidate anyway" (a strict subset in 94%). Worth recording
as method: write the measurement, not the mechanism-shaped story.

4. **Measured, and the exclusion is harmful as designed.** Same protocol, threshold 3:

   | arm | planned | attempts | verified |
   |---|---:|---:|---:|
   | `full` | 2 | 1 | **0** |
   | `no_feedback` | 28 | 55 | **22** |

   The full system lost every repair. **29 of 31 contracts produced no round at all**,
   silently -- retrieval returned nothing, `plan.patches` was empty, and the loop moved
   on without recording a reason.

   Two design errors, and the second falsifies a claim made above.

   *The exclusion cascades.* `vuln.cei_reorder` trips first; the next-ranked repair is
   proposed in its place, fails, trips too; and so on until retrieval is empty. Verified
   directly: after three recorded failures the candidate list goes from
   `[cei_reorder, explicit_overflow_check, short_circuit_ordering]` to
   `[nonreentrant_guard, ...]` -- the substitute, which then follows the same path.

   *It is not recoverable, contrary to the claim above.* An excluded pattern is never
   proposed, so no round can succeed with it, so `record_success` never clears its
   streak. The circuit breaker has no half-open state, so it cannot re-close. As
   implemented the exclusion is permanent -- precisely the GasAgent property it was
   introduced to improve on.

   The root cause is the context key. `failure_context` returns a single precondition,
   and on this corpus that is `has_external_call` for nearly every vulnerable function,
   so **"contextual" degenerates to "global"**. That is the finding: the value of a
   contextual blacklist is entirely a function of the granularity of its context key,
   and at this granularity it is measurably worse than no blacklist at all.

   So `failure_blacklist_n` defaults to **0** — off — on evidence rather than caution.
   The soft discount is unaffected and stays on. Turning the exclusion back on wants two
   changes this run has now motivated: a key on the subset the pattern actually
   `REQUIRES`, and a trial admission that lets an excluded pattern prove itself again.

   The instrumentation added for this arm had the same blind spot it was built to remove:
   `blacklisted` was summed over rounds, and the destructive case produces none, so the
   artefact reported 7 exclusions for a run in which 29 contracts were shut out. It now
   counts at retrieval.

5. **Both design errors fixed, and re-measured.** `record_suppression` counts what an
   open breaker withholds and the retriever admits one trial every
   `failure_trial_every` suppressions -- the half-open state point 4 found missing. And
   the breaker no longer empties the candidate set: when every survivor is blacklisted,
   the least-discredited one (shortest streak, then fewest cumulative failures, then id)
   is admitted on trial. The mechanism may cost a round; it may not cost the contract.

   Same protocol, same threshold, both arms on pipeline digest `ff9574452cfb4b47`:

   | arm | planned | attempts | verified | blacklisted | on trial |
   |---|---:|---:|---:|---:|---:|
   | `full` | 28 | 37 | **16** | 156 | 79 |
   | `no_feedback` | 28 | 55 | **22** | -- | -- |

   The collapse is gone -- 0 verified becomes 16, and 29 contracts with no round at all
   become 3. It is not a vindication: six contracts verify without the mechanism and not
   with it, and none goes the other way.

   **The six are patcher coverage, not threshold.** On every one of them no round ever
   reached a judgeable patch: three rejected every round as `patcher no-op`, three mixed
   no-ops with undecided rounds. `DeterministicPatcher` registers rules for **5 of the
   library's 16 patterns**, so excluding `vuln.cei_reorder` -- one of the five that does
   anything -- promotes `vuln.nonreentrant_guard`, one of the eleven that cannot, and the
   round writes nothing. Reproduced deterministically against the fake store in
   `tests/test_contextual_blacklist.py`, and it matches the substitution point 4 observed
   against a live graph.

   So this arm measures the blacklist *and* the rule library's coverage together, and the
   coverage term is the larger one. **The deterministic arm cannot price this mechanism.**
   `failure_blacklist_n` stays 0, now on a measured net cost of six rather than on a
   measured collapse.

   The instrumentation had to be extended twice more to get here, which is the recurring
   lesson of this section: `on_trial` did not exist, so a floor that rescued every
   exclusion would have been indistinguishable from a blacklist that excluded nothing.
   Both columns are still *counts*, so a run cannot yet say which pattern it excluded, nor
   whether a trial came from the periodic timer or the floor.

6. **Measured under `--patcher llm`, and the coverage term was the whole of it.** Same
   corpus, same threshold, two graph-warmed passes, no quota abort:

   | arm | planned | attempts | verified | blacklisted | on trial |
   |---|---:|---:|---:|---:|---:|
   | `full` | 28 | 78 | **23** | 125 | 69 |
   | `no_feedback` | 28 | 88 | **23** | -- | -- |

   The six repairs the mechanism destroyed under the rule library do not reappear. The
   patterns it excludes are the other side of that same fact -- `vuln.nonreentrant_guard`
   35x, `vuln.access_control_modifier` 34x, `gas.short_circuit_ordering` 26x, none of
   which the rule library can apply at all.

   **It is not a null.** The two arms agree on every contract's stage, round count and
   accepted count, and differ exactly where the mechanism acts: relative to
   `no_feedback`, the full system shifts by *benign divergence −13*, *exploit not closed
   −3*, *undecided +9*, *no-op +10*. It suppresses sixteen rounds that would have
   produced a patch the oracle refutes and produces nothing in their place. No repairs
   bought, fewer wasted.

   That distinction was nearly lost. `identical_to` compared four fields and the note
   printing "byte-identical to the full system across every contract" never called it,
   firing on a matching `verified` count instead. It now compares rejection reasons, and
   the report consults it. The lesson is the section's own: **a null reported from a
   check that cannot see the mechanism is not a null** -- the fourth time on this one
   feature that the instrumentation, not the mechanism, was the thing at fault.

   Single run, and the LLM arm's run-to-run variance is wide, so read ±0 as "no large
   effect in either direction".

7. **The `REQUIRES`-scoped key, measured without running anything.** The key space under
   each scheme is derivable from the corpus and the library, so point 4's claim is
   checkable directly. Over the 31-contract reentrancy class, 85 functions with an active
   context:

   | | distinct key values | edges per failure |
   |---|---:|---:|
   | now (alphabetically first active precondition) | **2** | 1.00 |
   | scoped (`requires` ∩ active) | **7** | 1.00 |

   The two current values are `has_external_call` (148) and `no_external_call` (76) --
   the key describes *the function*, so every pattern on every function lands in one of
   two buckets. The scoped key describes *why the pattern applies*:
   `storage_to_memory_cache` → `repeated_state_read`, `access_control_modifier` →
   `unprotected_state_mutation`, `cei_reorder` → `write_after_external_call`,
   `replace_weak_randomness` → `timestamp_in_branch`. It also preserves the one-edge
   invariant `failure_context` was written to protect: the intersection is a single
   precondition on every function measured, so a failed round still costs one edge.

   Read carelessly the per-pattern *count* looks like a regression -- three patterns go
   from two keys to one. That is the point rather than a cost: their failures stop being
   split across two buckets that mean nothing and are attributed to the one condition that
   made the pattern applicable.

8. **A defect found on the way there, and deferred on purpose.** The analysis turned up
   one function whose precondition set is self-contradictory --
   `ModifierEntrancy.airDrop()` reports `no_external_call` **and**
   `write_after_external_call`. `_function_facts` counts calls over `fn.nodes` only, while
   the reentrancy detectors that set `state_write_after_call` follow modifiers. The call
   is in `supportsToken()`, a modifier.

   `vuln.nonreentrant_guard` requires `has_external_call`, so it is excluded with "unmet
   preconditions" on this function. **That reads worse than it is, and the first version
   of this note said so too strongly** -- "the reentrancy guard denied on a reentrancy
   vulnerability". Applying the fix and re-extracting the whole corpus says otherwise:

   | across all 419 corpus functions | changed |
   |---|---:|
   | `n_external_calls` | 1 |
   | active preconditions | 1 |
   | **candidate set** | **0** |

   No repair was ever lost. `vuln.cei_reorder` **subsumes** `vuln.nonreentrant_guard`, and
   `cei_reorder` is offered on `airDrop()` both before and after -- so the S4 dedup would
   have dropped the guard anyway, for a correct reason. The claim to keep is the narrow
   one: the precondition set is self-contradictory, which is a latent defect rather than a
   live loss.

   It is still worth fixing, and not only for tidiness. `has_external_call` is what the
   blacklist keys on for two of the seven patterns above, and `symbolic_eligible` gates
   T3 on `n_external_calls == 0` -- so a wrong count reaches the oracle's tier selection,
   not just retrieval. That last consumer is also why the fix cannot be smuggled in under
   `--resume-across-pipelines` while the LLM arm is mid-resume: it can change a row, even
   if on this corpus it does not change a candidate.

   The same blindness exists twice. `corpus.count_external_calls` repeats the expression
   and its docstring says "matching `kg/facts.py`", so the fix is one function used by
   both rather than the same edit made twice.

   Recorded as `xfail(strict=True)` in `tests/test_modifier_external_calls.py`, which
   turns into a failure the moment the fix lands and the marker is left behind.
   **Landed 2026-09-17** (`faa08bb`) once the arms in flight had finished; the markers
   came out and the tests pass.

9. **The `REQUIRES`-scoped key: implemented, measured, and a global blacklist by
   construction** (2026-09-24). Implemented as point 7 specified -- the first precondition
   the pattern requires that is active -- and at first made the default. The measurement
   said otherwise: under the rule library at threshold 3 it cost **ten** repairs, against
   six for the original key. The reason is structural, and point 7's analysis missed it:
   stage S1 admits a pattern as a candidate only when *every* precondition it requires is
   active, so `requires ∩ active == requires` for every candidate and the key is a
   constant per pattern. One breaker per pattern is GasAgent's flat global blacklist --
   the design the contextual one exists to improve on. Point 7's "7 distinct values
   against 2" counted values *across* patterns and never within one.

   So the original key is the default again and the requirement key is a named option
   (`SOLSMITH_FAILURE_KEY=requires`, `run_ablation.py --failure-key`). Both feedback
   sweeps are measured on one pipeline by `scripts/reproduce.py`, at an explicit, recorded
   `--blacklist-n 3`; the originals set that threshold in the environment, which reached
   no artefact. A key contextual *within* a pattern would have to come from what varies
   across the functions it applies to -- `active - requires` -- which the requirement key
   discards by construction.

10. **Both keys on the final pipeline** (2026-09-27, digest `a45f3c9d`, fuzzer seeded and
   single-threaded). The original key costs **nothing**: `full` and `no_feedback` both
   verify 22, with 117 pattern-rounds excluded, 72 handed back, and 11 rounds the oracle
   would have refuted turned into no-ops and undecided rounds. The six of point 5 do not
   reproduce; that run predates the fuzz seed and its configuration was not recorded, so
   the change responsible is not isolated. The requirement key still costs **ten** (12
   against 22). The contrast is now the clean one: contextual costs nothing, global costs
   ten.

Still open: a key built from `active - requires`, and at what threshold (if any) the
exclusion starts to pay rather than merely not cost. `failure_blacklist_n` stays 0.

### 8. Baselines and ablations  *(week 18–22)*  — **RQ2 DONE, RQ4b RUNNABLE**
`scripts/run_baseline.py` runs five arms (joint, gas_first, vuln_first and their
guarded variants). Both faithful sequential orders ship a broken contract while
Slither reports success in every arm; see docs/EXPERIMENTS.md RQ2.

The component ablations are now runnable rather than merely named:
`solsmith/eval/ablation.py` defines the arms and `scripts/run_ablation.py` runs the
corpus once per arm. They work with `--patcher deterministic`, so the whole table
reproduces exactly and needs no API key. Two design points that took the most thought:
an arm that weakens *acceptance* is not comparable on verified counts, so
`no_outer_loop` runs the full oracle anyway and reports how many of its acceptances that
oracle refutes; and a refutation is held apart from an undecided round, because a harness
that will not compile is infrastructure and counting it would inflate the finding.

Remaining: `raw_llm` and `self_refine` (RQ4a), which need the LLM patcher and compete
with the corpus LLM arm for the same daily quota. Both are implemented and validated live;
their corpus runs over the reentrancy class are steps of `scripts/reproduce.py`, which
schedules them around the quota, and `scripts/rq4a_table.py` renders the result.
`no_feedback` is done -- it ran under both patchers; see section 7 points 4-6. Original
note follows.

Reproduce the five baselines. Build `sequential` carefully; it carries the argument.

### Closed: the pipeline now proposes contract-scoped patterns

`ConstrainedRetriever` has two entry points. `retrieve()` handles FUNCTION-scoped
patterns, once per function; `retrieve_contract()` handles CONTRACT-scoped ones --
declaration rewrites -- once per contract. `solsmith analyse` calls both. `optimise()`,
the pipeline behind every number in docs/, calls only the first.

Three of sixteen patterns are therefore unreachable in every measured run:
`gas.immutable_or_constant`, `gas.struct_packing`, `gas.bitmap_role_packing`. The gas
family is under-represented in every funnel, so the reported gas figures are a lower
bound on what the library can do rather than a measurement of it.

The larger cost is the synergy edge the README leads with.
`vuln.access_control_modifier` ENABLES `gas.bitmap_role_packing` -- "the repair creates
the role registry the optimization compacts" -- spans the two scopes, and the planner's
bonus applies only to enabled patterns that are *also selected*. A contract-scoped
pattern is never a candidate, so that bonus is structurally unreachable in the pipeline
and the headline synergy example has never been exercised by an experiment. The other
ENABLES edge, `gas.cached_array_length -> gas.unchecked_increment`, is FUNCTION ->
FUNCTION and does fire.

Fixed once the two sweeps in flight had finished -- changing what the pipeline proposes
mid-sweep is how an artefact set becomes a mix of versions, which cost a sweep the same
day. `tests/test_contract_scope.py` covers it, including an assertion that the contract
round is retrieved *outside* the per-function loop: doing it inside is the obvious way to
"fix" this and is worse than the gap, because a declaration-level rewrite would then be
proposed once per function with each round reverting the last.

The deterministic patcher carries no rule for any of the three, so on that arm every
contract-scoped round is a no-op: `rounds` and `patcher no-op` rise together, `attempts`
and `verified` do not move. The committed artefacts predate the change; see the note in
docs/RESULTS.md for exactly which columns that affects.

### Target selection: which contract is the file about?

`optimise` used the first `contract` declaration in the file for everything. On **19 of
the 46** multi-contract SmartBugs files that is not the subject, and the misses matter:
`Ownable` instead of `TokenBank` (four files), `ERC20Basic` instead of `SmartBillions`
and `PausableToken`, `Proxy` instead of `VaultProxy`, `Token` instead of `LedgerChannel`
-- the contract the SpankChain hack was about.

`select_target` ranks on *has a high/medium Slither finding*, then on fuzzable entrypoint
count, excluding interfaces and libraries. Each clause is there because a simpler rule
failed on a real file:

* **entrypoints alone** picks the `attack` PoC on `modifier_reentrancy.sol`, because an
  exploit contract has more surface than its victim;
* **findings alone** picks `Token` over `TokenBank` on `0x627fa62c`, where the findings
  are spread 2-to-1 the wrong way;
* **without excluding libraries** it picks `ECTools`, a signature-recovery library, over
  `LedgerChannel`, because Slither's `is_interface` is False for a library.

All 19 changed selections were reviewed by hand. `multiowned_vulnerable.sol` moves from
`MultiOwnable` to `TestContract is MultiOwnable`, which is the concrete deployable
contract carrying the inherited flaw and is what a harness would deploy anyway.
`parity_wallet_bug_1.sol` cannot be analysed by Slither at all, so it falls back to the
first declaration and records a note.

`scripts/validate_attackers.py` calls the same helper. The two disagreeing about which
contract to look at is part of why its reach figures and the pipeline's undecided rate
diverged.

### 9. Pareto sweep, writing  *(week 22–26)*  — **sweep DONE, writing in progress**

`scripts/run_pipeline.py --pareto` runs the full pipeline at eleven weightings and
`scripts/pareto_table.py` renders RQ5; see docs/RESULTS.md. On `bench/vault` the frontier
is flat for a stated reason -- the weighting drops a pattern the rule-based patcher would
not apply there anyway -- and `solsmith frontier` shows the plan moving where the
measurement cannot.

The results chapter is docs/RESULTS.md, generated from committed artefacts. Every
artefact is regenerated by `scripts/reproduce.py` on one pipeline revision, and
`scripts/results_table.py --check` refuses to pass while any document disagrees with
them.

### 10. Midterm soundness work and its re-measurement  *(October 2026)*

**Closed** (pipeline `94025a55`, re-measured 2026-10-05):

- *Lock-out gap in the benign half* (075c3de). CONDITIONAL's benign relation accepted a patch
  that refused every ordinary caller; the demo's `Vault.withdraw()` owner check passed both
  halves. `testDiffLockout_<fn>` now requires an ordinary call the original serves to be
  served by the patch, unless the call had a privileged effect (destroyed, emptied,
  overpaid, took a role). Rule library: 64 verified, none of September's 63 lost; 13
  lock-outs refused, 10 of them rounds September could only call undecided.
- *Compile errors read from forge's JSON* (075c3de); 10 rounds once filed as "measurement
  failed" are now "does not compile".
- *A baseline that does not build stops the contract* (2db98a5). The JSON fix had removed
  the accidental raise that used to stop it, and a broken gas probe then blamed 19 patches
  and tripped `vuln.cei_reorder`'s blacklist -- a feedback sweep read 13 against 22.
- *Generated parameters no longer shadow the deployments* (a69da50). `address a` made one
  benign test call the fuzzed address; that repair now verifies.
- LLM request timeout; accepted rounds record their patterns.

**Closed since, awaiting re-measurement** (every committed artefact is stale against
these until `scripts/reproduce.py` re-runs them):

- *Tooling lost eight contracts before a plan* (2f8173b). An exact `pragma 0.4.24` was read
  as a lower bound and given a compiler it rejects -- `solc_for_pragma` now evaluates the
  constraint, comparators and `||` included. Constructors that read `tx.origin` deploy
  under a matching prank; unlinked libraries are linked to fixed addresses and etched
  into the harness; the block gas limit is 30M, so large legacy constructors deploy.
  Eight of eleven recovered, three of them to verified repairs (`overflow_simple_add`,
  `unchecked_return_value`, `0x52d2e0f9`), `spank_chain_payment` among the rest.
- *A refused call counted as a gas saving* (20f313f). `testServe_<fn>` asks whether an
  ordinary call is served; a function served before the patch and refused after is
  dropped from the gas delta and reported as `refused`. Vault's lock-out read +0, not a
  saving.
- *T2 retry* (20f313f): unreadable forge output is retried once before "inconclusive".
- *Access control only where privileged* (cec88a2). `unprotected_state_mutation` now also
  requires a privileged effect -- writing an address or an address registry, selfdestruct,
  or sending the contract's balance or to a caller-chosen recipient. `deposit` and
  `withdraw` no longer draw an owner check; `setOwner`, `grant` and `sweep` still do.
- *Failure credit* (ecc1980). A rejection is charged to the patterns the patcher applied
  (the rule library says exactly; the LLM is still charged for the whole plan), and a
  no-op records nothing.
- *`reject_details` keeps its verdict tags* (377679d): the cap is 400 characters.

**Known limits, not fixed:**

- `parity_wallet_bug_1` pins `pragma solidity 0.4.9` and, per its own header, does not
  compile on 0.4.11 or later; forge passes `--allow-paths`, which solc only accepts from
  0.4.11. No compiler forge can drive builds it.
- `governmental_survey` cannot be deployed: a non-payable constructor requires ether.
  A corpus defect.
- `roulette` matches no pattern in the library. A coverage gap, the one honest loss of
  the three.

### 11. Evaluation 2: RQ2 at benchmark scale, and the actors hardened  *(Oct–Dec 2026)*

The plan for the second evaluation (midterm report, Future Scope) is three items: harden
the behavioural checks so they cover more contract patterns, run joint planning against
sequential composition on the benchmark rather than two case studies, and finish RQ1/RQ3
on all 143 contracts.

**RQ2 at scale -- method.** The case studies were built to contain a conflict; whether
the benchmark contains any is checked statically first (`scripts/rq2_opportunity.py`:
facts and retrieval, read inside a scaffold as the pipeline reads them). The experiment
itself is `scripts/run_rq2_corpus.py`. Three arms, one patcher, one library:

- *joint* -- the planner over both families, with safety edges;
- *gas_first*, *vuln_first* -- the planner *within* one family per pass, no safety edges.
  In-family reasoning is kept and everything that crosses families is dropped, which is
  the one thing RQ2 asks about. (`run_baseline.py`'s single best candidate per family is
  the same thing on the case studies; on the corpus two repairs tie, the tie goes to one
  the rule library cannot apply to that shape, and the arm does nothing -- a loss caused
  by tie-breaking.)

The oracle is the judge and is in no arm's loop -- putting it in the joint arm's loop
would compare "with a verifier" against "without one", which is RQ3. Each arm's final
contract is checked against the original per changed function, by the same actors for
every arm: one per repair retrieval proposes there. Judging by the patterns an arm
*applied* gave each arm its own adversary -- `PrivateBank.CashOut` closes its reentrancy
through an overflow guard (the re-entrant unwinding underflows and reverts), which only
the reentrancy actor shows.

**Actors -- the unchecked-call actor counted a call that paid no one.** Its exploit test
was "the target reported success and nothing arrived", which any call that pays no one
also passes: `TokenBank.Deposit()`, and `WithdrawToken` behind `if (owner == msg.sender) _;`,
which skips its body for anyone else -- on the original and on a correct repair alike, so
the repair was filed as leaving the exploit open. The actor now establishes that the
target *attempted* a payment or callback to it (in a self-call that always reverts, so it
changes nothing) before counting one ignored. `tests/test_unchecked_actor.py` runs the
actor under forge; against the old actor it fails on exactly these two shapes.

**Two harness false positives, found by the first validation run.**

- *Differential calls forwarded all gas* (392059e). `proxy(0x0C, data)` reaches a BLS
  precompile that burns everything on malformed input; under the 30M block limit
  (2f8173b) the test frame itself ran out of gas and was filed as a benign divergence on
  three proxy contracts. Every call to either contract now gets the same `CALL_GAS`.
- *Helpers created by the contract compared as raw addresses* (f7ffe36). `PrivateDeposit`
  deploys its `Log`; the original's and the patch's differ by construction, so its storage
  diverged on every input and a correct overflow guard was refuted. Words now match when
  each is the contract its own deployer created at the same creation index.

**The gas rewrite that RQ2 is about never fired on the benchmark** (d8bdd8c).
`gas.storage_to_memory_cache` matched `uint256 public x` only; SmartBugs keeps balances in
mappings, so every verified rule-library repair reported +0 gas and the corpus arms could
not differ. It now hoists `m[k]` read twice (k `msg.sender` or a parameter): 22 functions in
15 files. On two reentrancy `Collect` functions this reproduces the hazard at corpus
scale: *vuln_first* applies the overflow guard, then the cache rewrites the guard's own
read to the cached value, and the repair stops closing the exploit (refuted); *joint*
reads CONFLICTS_WITH and does not cache (upheld).

**Validation before the campaign** (rule-library arm, `workdir/oct12/rq1-det-4.json`,
pipeline a6c89ac4, against the committed October artefact on 94025a55):

| | October | now |
|---|---:|---:|
| verified | 64 | **74** |
| shipped | 202 | 210 |
| refuted | 68 | 25 |
| vacuous | 48 | 18 |
| benign divergence | 7 | 3 |
| lock-out | 13 | 4 |
| undecided | 70 | 111 |

All 64 kept; ten added. Most of the fall in refutations is the unchecked-call actor no
longer counting a call that paid no one; those rounds are now undecided, which is what
they were. The first version of that probe lost 17 verified contracts -- a bare
`a.call()` with no value and no data left no evidence -- and was fixed (a5aebaa) before
this run.

**Open:**

- *A gas rewrite is rejected with an undecided repair.* On 0.4.x the overflow guard is
  proposed almost everywhere, so the mapping cache always rides in a mixed CONDITIONAL
  round, and when the repair cannot be demonstrated the round -- cache included -- is
  rejected: no verified rule-library repair changes runtime gas. A gas-only follow-up
  round (STRICT) for a rejected mixed plan would recover it; the saving on SmartBugs is
  one warm SLOAD per call, so this waits for the 0.8.x benchmark, where the gas patterns
  apply.
- *Durations are awake time* (sleep-safe limit, this batch): a laptop that sleeps
  mid-campaign no longer turns contracts in flight into timeouts.

**The campaign was stopped at launch for a measurement defect** (2026-10-13). The gas
probe for a contract too old for forge-std embeds its creation bytecode, compiled when the
probe is written -- before any patch -- and nothing refreshed it. On every such contract
(most of SmartBugs) runtime gas therefore could not move: every verified repair read +0 and
no gas-only round could pass its improvement check. `ForgeRunner.measure` now recompiles
the source and rewrites the probe's bytecode first (c85cef0).

With gas measurable, three more rules (87ca2a0; 8 of 16 patterns now):
`vuln.nonreentrant_guard` (a mutex modifier, lock in a fixed hashed slot), which repairs
the `if (call()) { balance -= x; }` shape the reorder rule declines and removes the
feedback ablation's coverage confound; `gas.cached_array_length`; and
`gas.immutable_or_constant`, which needs the storage comparison to follow a changed layout
(802357c: variable by variable, from Slither's layout, when the two differ).

Validation on the full corpus (rule library, `../solsmith-dev/workdir/dev/rq1-det-dev.json`,
against `workdir/oct12/rq1-det-4.json`): verified 74 -> **85**, none lost; 44 contracts now
show a runtime gas change (a constant `MinDeposit` -2100 per call; an overflow guard +238);
no-ops 463 -> 425; refuted 25 -> 41, as more rounds reach the oracle. Among the new
refutations is the one the oracle exists for: `NameRegistrar.unlocked` is never assigned
in the text, so the constant rule applied, but the contract's uninitialised storage
pointer writes it through slot 0 -- making it constant changes behaviour, and T2 refuted
the patch.

### 12. Evaluation 3, first batch  *(Oct 2026)*

The Evaluation 2 snapshot (a2f80e5, pipeline 316bb3ec) is committed. The next batch,
validated on the full corpus before its campaign (`workdir/oct23/rq1-det.json`, rule
library): repairs 73 -> **78**, none lost; verified contracts 78 -> 91; contracts saving
runtime gas 14 -> 22; compile failures 12 -> 5; no timeouts.

- *Rules:* an owner introduced where a contract has none (SimpleSuicide, Lotto); the
  overflow guard covers `x--`, `x++` and `x = a + b` (arbitrary_location_write_simple); the
  scalar storage cache keeps its variable's type and leaves `++`/`--`/`delete` on storage.
- *Oracle:* access control proposed for a delegatecall to a caller-chosen address and for
  granting a role in an `address => address` map; the lock-out licence accepts a
  delegatecall into the caller's address and a wrapped storage word; the access-control
  actor shows a takeover by delegatecall (a marker in a slot no compiler allocates) and
  the arithmetic actor an underflow by wrap. Proxy now verifies.
- *Gas:* a rejected mixed round is followed by its gas rewrites alone (STRICT); a probe that
  hits the block limit on one side is excluded as exhausted.
- *Reporting:* the ablation report lives outside run_ablation.py's digest; three repeats of
  the LLM arm on reentrancy measure its run-to-run variance.

**Open.** Refutations rose 40 -> 75, mostly the oracle refusing rules that now apply more
widely: an owner check introduced on a game's payout (`guess`, `play`, `payOut`) is a
lock-out, because statically "pays the whole balance to the caller" cannot tell a winner
from a drain. The lock-out probe refuses every one of them; the cost is rounds, not wrong
results. Four classes still have no pattern at all -- denial of service, front-running, time
manipulation, bad randomness -- which the plan schedules for the final evaluation.

**Measured** (the Evaluation 3 campaign, pipeline 8222b178, 2026-10-23/27). Repairs **77**
against the validation's 78: the difference is `0x52d2e0f9`, which took 1357 s in the
validation and hit the 1800 s per-contract limit under campaign load -- a load-dependent
loss, the second time this contract has gone that way. Refutations 74 (vacuous 50, benign
15, lock-out 9). The LLM arm repairs 59 (55 at Evaluation 2); three repeats of it on the
reentrancy class repair 23 to 25. The new figures and what they change are in RESULTS.md.

One cross-check needed fixing as a result. The actor-gap table's "verified while the
validator calls them unexploitable" row, pinned at zero in prose, had read 3 at
Evaluation 2 and read 6 now: four contracts verified on gas alone, and two repaired by an
actor of a different class than the file's label, which the validator -- one actor, chosen
from the label -- never ran. `validate_attackers.py` now also runs every actor and records
`any_actor`, and the soundness test reads that.

### 13. New patterns for the classes the library had nothing for  *(late Oct 2026)*

Branch `eval3-patterns`. Two patterns, each with a fact, precondition, security property,
rule and actor, and each with a first repair in a class that had none:

- **`vuln.blockhash_window`** (bad randomness). `blockhash(n)` is zero more than 256 blocks
  back; a stored guess of zero wins by waiting. Rule: require the block inside the window
  before reading its hash. Actor: lock in zero, roll 300 blocks, settle.
  `PredictTheBlockHashChallenge.settle()` verifies. Where the read sits in a public getter
  (`Lotto.getHashOfBlock`) the guard refuses honest callers and the lock-out probe refutes
  it; guarding the payout that consumes it (`cash` -> `calculateWinner`) is not a guard
  but a redraw, since after 256 blocks no honest player could cash either.
- **`vuln.pull_over_push`** (denial of service). A payment whose failure reverts the
  function lets its payee freeze it. Rule: credit a ledger and add a withdrawal. Actor:
  join as a payee that refuses payment, then try what that freezes -- an honest outbid, an
  honest call of the function, the operator calling it -- and count an exploit only by
  contrast (served while accepting, refused while refusing). `DosAuction.bid()` and
  `Ethraffle.endRaffle()` verify.

Two general changes this required: differential tests take their entrypoints from the
*original* (a function a repair adds is out of scope; one a patch removes is still called),
and an address variable is a role only if something authorises against it (an auction's
`currentFrontrunner` is not one).

**Not attempted, and why.**
- *Gas-limit denial of service* (`dos_address`, `dos_simple`, `dos_number`, `list_dos`): the
  vulnerable state needs more gas to reach than one test transaction has (five growth
  calls of ~7.7M against a 30M limit), and fabricating it with storage cheats either costs
  as much or leaves zero-valued slots that are cheap to clear. A sound demonstration needs
  a multi-transaction runner or gas-metered extrapolation.
- *Front-running* (`FindThisHash`, `odds_and_evens`, ERC-20 `approve`): the fixes are
  commit-reveal or an interface change, multi-transaction by nature. One contract
  (`EthTxOrderDependenceMinimal`, an owner lowering a reward under a pending claim) has a
  local fix, too few to justify a pattern yet.
- *Weak randomness proper* (`roulette`, `guess_the_random_number`): needs entropy the
  attacker does not control -- a VRF or an oracle -- which no local rewrite provides.

**Validated before merge** on the full corpus (rule library, `workdir/dev/rq1-det-patterns.json`
in the worktree, against the Evaluation 3 snapshot): repairs 77 -> **81**, none lost --
`old_blockhash`, `auction` (`DosAuction`) and `etheraffle` through the new patterns, and
`0x52d2e0f9`, which the snapshot lost to the per-contract limit and which finished on a
quiet machine. Compile failures 5 -> 0 (the `++` misparse, the cross-contract declaration
and the stack-room guard). The access-control class is unchanged at 11, so the role
refinement cost nothing there. Refutations 74 -> 78, each the oracle refusing rather than
anything lost: three vacuous `blockhash_window` rounds on `smart_billions`, the
`getHashOfBlock` lock-out described above, and a lock-out on `0x52d2e0f9` now that it runs
to the end. The per-contract limit is raised to 2700 s for the next campaign
(`reproduce.LIMIT`), so that last contract stops depending on machine load.

### 14. The oracle checked against itself  *(late Oct 2026)*

Branch `eval3-symbolic`. It began as wiring tier 3 into the corpus and became an audit of
the oracle: every verdict that moved was replayed on forge, and each defect below has a
test that fails without its fix.

- *Tier 3 never ran on legacy code.* The bytecode-deployed STRICT template -- 142 of the
  143 files -- had no slot for the symbolic twins, so halmos found nothing to prove and
  every round reaching tier 3 was inconclusive. The explanation on record, the
  `symbolic_eligible` gate, admits 10 of the rule library's 12 accepted gas-only rounds.
  Wired, a twin run from the harness's one concrete state "proved" that timelock's
  `withdraw()` never succeeds; the twins now take a symbolic caller, timestamp, block and
  value, carry reachability witnesses, and decide a round only through the target's own
  twin, proved and reachable. Tier 3 runs on STRICT rounds tier 2 passed, and only
  refutes or strengthens: it settles 11 accepted rounds, and refutes `EtherLotto.play`,
  whose cached pot pays a winner 9 wei in the original and underflows in the patch.
- *Tier 2 never sent ether.* Payable functions were compared at `msg.value == 0` only
  (37 rule-library and 45 LLM accepted rounds target one); the value is now fuzzed.
- *A harness that never ran passed.* forge reports a failed `setUp()` or constructor as a
  result of its own, and `_fuzz` read only `testDiff*`/`testAdv*`: a harness that could
  not deploy came back HOLDS, and under CONDITIONAL "exploit not closed". The twins moved
  to their own contract (they had doubled `smart_billions`' harness past the deploy
  limit), and a harness over 16 entrypoints is split into chunks that each deploy -- the
  same `setUp`, seeds and actors, a share of the tests each. Not a higher gas limit: the
  actors spend what a test is given, 96.9M of 100M on `smart_billions`.
- *The seeded workload* drew every payable call from one 100-ether purse, which DrainMe's
  eight ran dry (`OutOfFunds`). Each call is funded and named, and a seed call the patch
  refuses is filed as the lock-out it is.
- *The adversarial half* read any actor failure as "the patch did not stop it"; only
  "patched contract remains exploitable" is, and an actor out of gas is undecided.
- *Inputs that were not the same input.* A fuzzed address naming the original, the patch
  or either side's attacker is a different thing on each side (`approveAndCall` to the
  original itself; `getBalance(atkB0)`, credited only in the patch). Excluded.
- *Scope.* Tier 3 refuted Splitter's `withdraw` through `newPuppet`'s twin, whose return
  value is a CREATE address; a round is decided by its own target's twin.
- *Reporting.* Rejection summaries printed tier 1's detail whatever declined; a tier-1
  regression ("introduced a finding: ..., unchanged=19") was bucketed a patcher no-op --
  4 rule-library and 19 LLM rounds in the Evaluation 3 artefacts.
- *Environment.* Projects copied forge-std with the cache's August timestamps, and macOS
  purges `$TMPDIR` files that look days unused: a run crossing the night lost it from
  every project in flight (19 rounds, in a validation run only).

**What it changes.** The Evaluation 3 artefact's 52 rule-library "exploit not closed"
rounds -- the vacuous repairs the existential half was credited with catching -- were 34
harnesses that never deployed, 10 owner checks on honeypot giveaways (lock-outs), 5 the
drained seed, 1 an actor out of gas, and 2 genuine: parity `kill` and U_BANK `Collect`.
§13's three vacuous `blockhash_window` rounds on `smart_billions` were the undeployable
harness. Validated on the full corpus (`workdir/dev/rq1-det-v6.json`, 7fa5a04, against
the Evaluation 3 snapshot): verified 93, repairs 81 -> **82** (DrainMe's `winPrize`, a
checked send the drained seed had blocked), none lost; exploits closed 83; tier 3 settles
11 of 105 acceptances. Refusals: exploit not closed 52 -> 3 (the two above, and DrainMe's
`becomePlayer`, whose owner check anyone passes through the misnamed constructor
`DranMe()`); lock-outs 11 -> 22; benign divergence 15 -> 6; actor blind 139 -> 182, most
of the rounds that now run at all.

**Found running the demo end to end,** 2026-10-31, each script claim checked against what
the command printed rather than against its exit code.

- *EtherBank was unrobbable.* The reentrancy actor gave up when its deposit was refused,
  so an actor credited a balance on a contract with no payable way in never withdrew it.
  Credit is now less than the contract holds, and a nested call counts only if it paid:
  after a correct reorder it sends 0 and succeeds, which read as the patch remaining
  exploitable.
- *A correct `immutable` was refused.* The gas probe called functions only, and reading
  `factory()` is what `immutable` makes cheaper. It now reads public value-typed state.
- *Harnesses and tier 1.* A harness that cannot deploy is re-rendered in smaller chunks,
  which closes PandaCore's last two rounds. Tier 1 samples Slither (four runs of the
  baseline, four of a patch that appears to move a finding) and counts only what the
  runs agree on, because `controlled-array-length` flickers on `lucky_doubler`.
- *A STRICT harness that could not compile.* Any contract with a balance mapping and no
  payable function had its gas rounds credit `atkA0`, which only a CONDITIONAL harness
  declares (`list_dos`).
- *What a pasted contract gets.* `check_return_value` wrote `require(x.call(...))`, which
  does not compile from 0.5, and did not match `call{value: x}` at all. The corpus is
  nearly all 0.4, so neither showed until a contract was pasted into the panel.
- *The gate.* `scripts/check.sh` had stopped passing: ruff 21 errors, mypy 5. It passes.
- *The script itself.* Both of Act 1's refusals had gone: the model now writes correct
  patches for Vault and Staking, so the moment the demo turned on no longer happened. It
  now uses two SmartBugs contracts on the rule library, a lock-out and a tier 3 refutation,
  neither of which depends on the model. `Vault.withdraw()` no longer moves on the
  frontier; `Staking.claim()` does, across the `CONFLICTS_WITH` edge itself. A refusal now
  says what differed and on which input, in the panel and the CLI.

**Reach, once the oracle could be trusted.** "Actor blind" was the largest bucket, and read
against SmartBugs' own `<yes> <report>` labels it was mostly one thing: a labelled line
reached, and an actor that could not pose the question there.

- *A payee that is not the actor.* The unchecked-call actor proved a silent failure by
  being the callee, so it could only question a payment to itself, and most of the class
  pays a party the contract stores or names (`whale.call.value(x)`, `owner.send(x)`). It now
  writes itself into each slot holding an address, which makes it that party, as caller
  and as payee, and puts a refusing stub at an address named in the source. The evidence
  is the same three parts: the payment attempted, success reported, nothing delivered.
- *A bound that is not monotonic.* What a correct check refuses at 2^128 it refuses at
  2^255, and a function that takes anything serves both, so refused at the first and served
  at the second can only be a wrap. So can a bigger input leaving a smaller word. That
  needs no knowledge of the contract, and it is `BECToken.batchTransfer`, whose overflow
  was exploited in 2018: two receivers and 2^255 make the amount 0.
- *Patches for them.* The overflow rule had no product, so the actor robbed BEC's patch
  too, correctly. It now guards `x = a * b`, `x *= y` and a product inside a check, and
  moves past a statement already guarded (`insecure_transfer`). A lock-out now follows up
  without the owner check, which had been taking the round's other repairs with it.
- *`vuln.memory_for_local`.* All three of the `other` class are an uninitialised local
  pointing at slot 0; on `name_registrar` the caller sets the flag the function checks.
  Nineteenth pattern, built as §13's were. The actor counts a low word only if it took
  the attacker's own value, since many functions write low slots legitimately, and the
  rule gives the local a value as well as a location, or tier 1 reads Slither's
  `uninitialized-local` as a new finding.

Reading what these accepted found two holes in them. A patch that made an owner-only
function always revert read as closing the exploit, and the ordinary-user lock-out probe is
refused on both sides there, so the actor now says whether the patch still pays a payee that
accepts. And `if (!c.call(...)) { return false; }` read as hiding the failure, when it is
reporting it: a false refutation of `Delta.tokens_buy`.

Measured (`workdir/dev/rq1-det-v8.json`, rule library, against validation 6): repairs 82 ->
**92**, none lost; verified 93 -> 103; exploits closed 83 -> 94; tier 3 settles 13 of 118
acceptances; exploit not closed stays 3. Gained: `BECToken`, `integer_overflow_mul`,
`tokensalechallenge`, `name_registrar`, `etherbank`, `reentrancy_insecure`, `daoPOLSKA`, `Delta`,
`B` and `KingOfTheEtherThrone`. `Centra4` was gained and given back by the stricter reading,
correctly: its next line reports the failure, and a stub cannot refuse only the first call,
because a revert erases its memory of having refused.

**Open.**
- The seed's equality check has no privileged-effect licence and the lock-out probe does,
  so seeding `DranMe()` performs the exploit. Kept that way: licensing it would accept
  owner checks on honeypot giveaways as repairs.
- A repair is judged against the whole contract, not its own function. The actor probes
  everything, so while another bug is open the round reads as robbed: on the `Roles`
  fixture `initialize` and `sweep` each hold the other's repair back. It refuses rather
  than accepts, and "exploit not closed" is 3 rounds of the corpus.
- `deploy=n/a` on a patch with an `immutable`: solc's estimate is infinite, so only the
  runtime saving is measured. `name_registrar`'s −46,534 is not a saving: fuzzed inputs that
  took the exploit path now revert, and the ordinary-argument probe cannot see that.
- No modern corpus: the 5,000 Etherscan files are all 0.4 and 0.5, so the gas half has
  never been measured on current Solidity.
- `random_number_generator` stays inconclusive, correctly: its one function is `private`,
  so no differential test can call it.
- ~~The LLM arm needs the same re-measurement, which needs quota.~~ Done in November on the
  final pipeline: the model repairs 65 contracts against the rule library's 92 (64 by both, 28
  by the rule library alone, 1 by the model alone), and RESULTS.md carries the comparison.
  `rq4-feedback-llm/` alone stays on the Evaluation 3 pipeline, by choice: it is four passes of
  the model, two to three quota days, and nothing in the thesis reads it.
