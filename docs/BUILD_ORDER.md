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

### 6. Dual loop end to end  *(week 13–16)*  — **DONE with a stub patcher**
`build_dual_loop` runs over `bench/vault`, single-pattern plans, JOR 1.0. Still to do:
run it with the real LLM patcher (needs a key), and enable multi-pattern rounds.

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
which is the distinction from GasAgent's flat blacklist. Still to measure: whether ESS
values converge and whether the penalty reduces wasted rounds across a real corpus.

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

Remaining: `raw_llm` and `self_refine`, which need the LLM patcher, and `no_feedback`,
which needs Neo4j and two passes. Original note follows.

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

### 9. Pareto sweep, writing  *(week 22–26)*
