# Build order

Ordered so that something measurable exists at the end of every step. Do not skip step 2
— without a measurement harness the graph fills with unverified numbers and everything
downstream inherits the error.

### 1. Corpus and toolchain  *(week 1–3)*  — **toolchain DONE**
Etherscan verified contracts or Smart Contract Sanctuary for the KG code layer.
`solc-select` for multi-version compilation. Pin one solc line (0.8.20) for the primary
experiments and treat cross-version behaviour as a secondary study.

### 2. Measurement harness  *(week 3–5)*  ← **NEXT, and the load-bearing step**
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

### 3b. ESS calibration  *(week 7)*
Cold start is real: with no evidence, every gas pattern scores zero and the planner picks
repairs at every α. Run each pattern in isolation over a small calibration corpus and load
the measured medians as seed priors before the main experiments.

### 4. KG population and retrieval  *(week 7–10)*
Load the seed library, run constrained retrieval over the corpus, and inspect the
exclusion reasons by hand on ~50 functions. Precision of the `REQUIRES` filter is
measurable here on its own, before any LLM is involved — a good early result.

### 5. Harness synthesis  *(week 10–13)*  ← BUILD-OUT #2
ABI-driven enumeration of fuzzable entrypoints; attacker-subclass selection keyed off the
Slither detector. Start with reentrancy only, then add access-control and unchecked-call
variants.

### 6. Dual loop end to end  *(week 13–16)*
Wire `build_dual_loop`. Run single-pattern plans first; enable the planner once
single-pattern rounds are stable.

### 7. Evidence feedback  *(week 16–18)*
Turn on `feed_evidence` and `record_failure`. Measure whether ESS values converge and
whether contextual blacklisting reduces wasted rounds — this is the self-improvement
result.

### 8. Baselines and ablations  *(week 18–22)*
Reproduce the five baselines. Build `sequential` carefully; it carries the argument.

### 9. Pareto sweep, writing  *(week 22–26)*
