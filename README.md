# SolSmith

Knowledge-graph-guided, dual-loop verified **joint gas optimization and security repair**
for Solidity.

M.Tech project. The core claim: post-generation contract refinement is a *constrained
optimization* problem, not a rewriting problem —

> minimise gas **and** eliminate vulnerabilities, subject to behavioural-equivalence
> constraints that differ per patch type.

Running end to end on 143 historically vulnerable contracts from SmartBugs, against a
211,893-node code graph built from 97,013 functions of real Etherscan Solidity.
**Every repair it accepts has had its exploit demonstrated against the original and then
demonstrably blocked by the patch** — no repair is claimed on a static analyser's
say-so. `docs/EXPERIMENTS.md` carries the funnel, the per-class table and the caveats;
`docs/DEMO.md` is a twenty-minute walkthrough.

## Why this is not just "GasAgent + SCPatcher"

Three things fall out of the joint formulation that neither system needs, and neither has.

**1. Optimizations and repairs are antagonistic, and nobody models it.**

| Pair | Interaction |
|---|---|
| `gas.storage_to_memory_cache` ↔ `vuln.cei_reorder` | the repair moves state writes ahead of the external call, invalidating the cached read |
| `gas.unchecked_increment` ↔ `vuln.explicit_overflow_check` | directly contradictory instructions on one expression |
| `gas.immutable_or_constant` ↔ `vuln.unguarded_initializer` | a slot written by an initializer cannot be `immutable` |
| `vuln.access_control_modifier` → `gas.bitmap_role_packing` | **synergy**: the repair creates the role registry the optimization compacts |

Running the two tasks in sequence does not resolve this — the second pass undoes the
first. That is the `sequential` baseline in `solsmith/eval/metrics.py`, and refuting it
is the empirical core of the thesis.

**2. The two patch families owe *different* correctness relations.**

```
GAS  patch  →  STRICT       ∀x. C(x) ≡ C'(x)
VULN patch  →  CONDITIONAL  ∀x ∈ Benign. C(x) ≡ C'(x)   ∧   ∃x ∈ Adversarial. C(x) ≠ C'(x)
```

The existential half has no analogue in prior work — yet without it, a repair that
changes nothing passes every check SCPatcher, GasAgent and SolAgent run.

**3. Retrieval can enforce safety, instead of auditing for it afterwards.**

`MAY_VIOLATE` edges connect gas patterns to the security properties they endanger. A
rewrite that would break a property the contract currently holds is excluded *before* a
refactor round is spent on it, rather than caught post-hoc by an Executor audit.

## Layout

```
solsmith/
  kg/          schema (Cypher DDL), Slither extraction, pattern loader, Neo4j store
               corpus.py  clone groups + GUF;  embed.py  CodeBERT / TF-IDF encoders
  retrieval/   precondition evaluators, 4-stage constrained retriever, MWIS planner
               rag.py     SCPatcher k-NN + three-stage rerank over the code layer
  agents/      prompts, patcher/refiner, LangGraph dual loop
  optimise.py  end-to-end entry point;  scaffold.py  throwaway Foundry projects
  doctor.py    `solsmith doctor`: required vs optional toolchain, with the fix for each
  paths.py     data files anchored to the checkout, never to the working directory
  web/         FastAPI server + single-page front end (`solsmith serve`)
  verify/      Forge runner, Slither delta, tiered equivalence, harness generator
  measure/     gas deltas, evidence feedback into the KG
  eval/        metrics (CPR/ERR/ORR + SEPR/CEPR/JOR); ablation.py  the seven RQ4b
               arms, threaded through `optimise`;  cost.py  per-run USD from split
               prompt/completion tokens, `None` when the model is unpriced
patterns/      seed library: 9 gas + 10 vuln patterns, 24 preconditions, 9 properties
scripts/       build_kg.py, run_pipeline.py, fetch_corpus.sh, eval_retrieval.py
               validate_measurement.py, calibrate_ess.py, run_baseline.py
               run_corpus.py  unattended corpus runs, reported as a funnel
               run_ablation.py  RQ4b, one corpus run per component ablation
               validate_attackers.py  adversarial reach, per vulnerability class
               results_table.py  regenerates the tables in docs/, and --check fails
                                 the build when a doc has drifted from the artefacts
               reproduce.py  every committed artefact from one command, scheduled
                             around the LLM quota
               check.sh      ruff, mypy and pytest -- the gates CI runs
               thesis_numbers.py  every measured figure the thesis quotes, as LaTeX
                                  macros read from the artefacts (--check)
               thesis_figure.py   the thesis's two graph figures, drawn from Neo4j
docs/          BUILD_ORDER.md, EXPERIMENTS.md, RESULTS.md (generated tables), DEMO.md
  thesis/      the thesis (ABV-IIITM template): SolSmith-thesis.pdf, and its LaTeX
               source -- `cd docs/thesis && tectonic -X compile main.tex`
```

## Quick start

Python 3.10+ and [Foundry](https://getfoundry.sh). From a clone:

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev,web,symbolic]"
.venv/bin/solc-select install 0.4.25 0.4.26 0.5.17 0.8.36
.venv/bin/solc-select use 0.8.36
brew install foundry                              # or: curl -L https://foundry.paradigm.xyz | bash

.venv/bin/solsmith doctor                         # what works, what is off, how to turn it on
```

`doctor` separates what is **required** (Python, forge, solc, Slither — without them no
contract can be optimised, and it exits 1) from what is **optional** and names the
capability each one switches on: halmos for the symbolic tier, Neo4j for the live graph,
an API key for the LLM patcher, the corpus for reproducing the experiments.

With only the required part:

```bash
.venv/bin/solsmith analyse fixtures/Vault.sol -v                     # facts, retrieval, plan
.venv/bin/solsmith optimise fixtures/Vault.sol --patcher deterministic   # verified rewrite
.venv/bin/solsmith serve                                             # http://127.0.0.1:8000
bash scripts/check.sh                                                # ruff, mypy, pytest: what CI runs
```

Tests that need something your machine lacks skip and say which tool they wanted; they do
not pass vacuously. Apple silicon: run scripts with `/bin/bash`, not an Intel Homebrew
bash — the latter forces x86_64 children that cannot load the venv's arm64 wheels, and
every shell script here guards against it.

**Reproducing the results.** Every table in `docs/` is generated from committed JSON
artefacts, and each artefact records the pipeline digest, the digest of the script that
produced it, every configuration value it ran with (including the LLM model and
temperature) and the toolchain versions. One command regenerates all of them:

```bash
bash scripts/fetch_corpus.sh                      # SmartBugs + Etherscan sample
.venv/bin/python scripts/reproduce.py --plan      # what is stale, and what would run
.venv/bin/python scripts/reproduce.py             # run until everything is current
.venv/bin/python scripts/results_table.py --write # rebuild the tables from the artefacts
```

It runs one step at a time, puts LLM work first whenever the free-tier quota is live and
resumes it after the daily reset, and fills the gaps with deterministic steps: about a
day of compute and three to four days of wall clock. `--no-llm` reproduces everything
that needs no API key.

Two commands worth knowing before anything else. The first runs every stage of the
pipeline and reports pass/fail per stage, skipping what your machine cannot supply; the
second is the browser interface, which is the shortest path to seeing what the tool
actually does:

```bash
scripts/e2e.sh                                  # unit, patterns, doc/artefact drift,
                                                # retrieval, graph, dual loop, measurement
python -m solsmith.cli serve                    # http://127.0.0.1:8000
```

`docs/DEMO.md` is a twenty-minute walkthrough built on the second one.

The measured loop needs Foundry (`brew install foundry`):

```bash
python scripts/validate_measurement.py bench/vault               # step 2 acceptance check
python scripts/run_pipeline.py --project bench/vault --contract Vault \
       --patcher deterministic -v                                # full dual loop, no API key
python scripts/calibrate_ess.py --project bench/vault --contract Vault
python scripts/run_baseline.py --project bench/staking --contract Staking   # RQ2
python scripts/run_ablation.py --corpus corpus/smartbugs/reentrancy         # RQ4b
pip install halmos                                               # tier 3 symbolic
```

The code layer (KG-RAG) needs a corpus but still no database:

```bash
scripts/fetch_corpus.sh                        # OpenZeppelin + SmartBugs + 5k Etherscan
python -m solsmith.cli index --corpus corpus --jobs 6            # clone groups, GUF, vectors
python -m solsmith.cli retrieve fixtures/Vault.sol --fn withdraw --show-prompt
python scripts/eval_retrieval.py .kgindex                       # retrieval quality on its own
```

Sample output on the reentrancy fixture:

```
Vault.withdraw()   external
  facts     n_external_calls=1, state_write_after_call=True, revert_string_count=2
  holds     access_controlled, no_weak_randomness, overflow_checked, return_checked
  candidates
      +1.000  VULN   vuln.cei_reorder             severity=HIGH
  plan      objective=+0.500  oracle=CONDITIONAL
      → vuln.cei_reorder

Vault.ratio(uint256)   external
  facts     repeated_state_reads={'totalDeposits': 2}
  holds     ..., cei_compliant, reentrancy_safe
  candidates
      +0.000  GAS    gas.storage_to_memory_cache
  plan      objective=+0.000  oracle=STRICT
```

Note the two different oracles: the repair round is checked under CONDITIONAL
equivalence, the optimization round under STRICT.

The full loop additionally needs Neo4j and an LLM. Copy `.env.example` to `.env` and set
the key; the template carries the settings the experiments used. Neo4j is best run
natively (below). `docker compose up -d neo4j` also works, but Docker Desktop's VM cost
about three cores at idle on the machine these results were measured on, which is enough
to push contracts across the per-round time limit.

**Running Neo4j natively.** This is worth doing because the graph-gated
half of this system — contextual negative feedback, `function_context` traversal, the
`Instance` evidence layer — is silently inert when no store is attached, and "the daemon
is not running" is an easy reason to leave it that way for months. On macOS, from the
**arm64** Homebrew (`/opt/homebrew/bin/brew`; a Rosetta Homebrew at `/usr/local` will
install an x86_64 JDK that works but runs the server translated):

```bash
/opt/homebrew/bin/brew install neo4j
/opt/homebrew/opt/neo4j/bin/neo4j-admin dbms set-initial-password solsmith-dev
/opt/homebrew/opt/neo4j/bin/neo4j start          # bolt on 7687, ~40 s to accept
python scripts/build_kg.py                       # 19 patterns, 24 preconditions, 9 properties
python scripts/run_pipeline.py --project ./bench/vault --contract Vault   # the full loop
```

The password has to match `Neo4jConfig`'s default or your `.env`, and
`set-initial-password` only takes effect *before* the database is first started.

`build_kg.py` seeds the **pattern layer** only. The 211,893-node figure quoted above is
the **code layer**, which is a separate ingestion — `solsmith index --corpus <dir>
--neo4j` — and takes hours over a real Etherscan sample. Everything in this README runs
without it: corpus runs read the local vector index in `.kgindex`, and the code layer adds
the graph-neighbourhood enrichment that `retrieve --neo4j` and the RAG prompt use. A graph
holding only the pattern layer answers `function_context` with nothing, which Neo4j
reports as a stream of "relationship type does not exist" notifications rather than an
error.

## Cold start — resolved by measurement, not by optimism

The problem below was real and is now fixed the way this section argued it should be:
seed priors that are still *measured*, just measured up front.
`scripts/calibrate_ess.py` applies each gas pattern **in isolation** on the calibration
corpus, measures the delta with the validated Foundry harness, and records the median.
Isolation is the point — a multi-pattern round yields a joint delta that cannot be
attributed, and calibration is the one place avoiding that is cheap.

Nothing is recorded unless the round compiled, kept the tests green, and passed its
equivalence check, so a prior means exactly what an `Instance` node means. Priors live in
a portable JSON (`kg/priors.py`) as well as the graph, because requiring a database to
answer "what has this pattern been measured to save" would make the calibration
irreproducible on a machine without one.

The effect on `Vault.ratio`, whose only candidate is `storage_to_memory_cache`:

```
        α:      0.0     0.2     0.4     0.6     0.8     1.0
before  →    +0.000  +0.000  +0.000  +0.000  +0.000  +0.000
after   →    +0.000  +0.010  +0.021  +0.031  +0.042  +0.052
```

Before calibration the objective is flat in α — the planner cannot tell an optimization
from a no-op, and at α=1.0, with all weight on gas, a gas pattern still scores zero.
After, the objective rises monotonically with α because the −188 measured on that pattern
is now in the graph. This is what makes the RQ5 Pareto sweep meaningful rather than
degenerate.

The original statement of the problem follows.

### Cold start — a real issue the smoke test surfaced

Empirical Saving Scores are computed from measured `Instance` evidence. On a fresh
graph there is none, so every gas pattern scores 0 and repairs win every planning round
regardless of α. Two options, and the choice belongs in the thesis:

- **Seed priors** — run each pattern in isolation over a small calibration corpus before
  the main experiments and load the resulting medians as initial evidence. Preferred:
  the priors are still *measured*, just measured up front.
- **Optimistic initialisation** — give unmeasured patterns a small positive prior so they
  get tried, and let feedback correct it. Cheaper, but briefly reintroduces the
  unverified-saving problem the design otherwise avoids.

`scripts/build_kg.py` deliberately does not write gas evidence, so whichever route is
taken has to be explicit.

## Status

**Working end to end on real Solidity**, gated by ruff, mypy and the test suite
(`bash scripts/check.sh`; `.github/workflows/ci.yml` runs the same three):

- solc through solc-select, with a solc-js shim in `tools/` for machines that cannot
  reach the official binaries
- `FunctionFacts` extraction from the Slither IR — hybrid: detector-backed where Slither
  already has a detector, custom IR walks where it does not
- four hand-labelled fixtures covering the precondition surface
- constrained retrieval, conflict-graph planning, equivalence-mode selection
- the SCPatcher code layer: corpus ingestion, clone groups, GUF, both encoders,
  k-NN + three-stage reranking, and an intrinsic retrieval evaluation
- `solsmith analyse` / `frontier` / `patterns` / `index` / `retrieve` CLI

- the measurement harness, validated against real Foundry (below)
- ABI-driven differential harness synthesis with four adversarial actor classes
- the dual loop running end to end on `bench/vault`

- the Neo4j layer, populated and queried: 19 patterns, 24 preconditions, 9 properties,
  a **211,893-node / 428,904-edge** code layer over 97,013 functions, and measured
  `Instance` evidence

- the LLM patcher, end to end against a real model, over the full SmartBugs corpus

- reproducibility as a mechanism rather than a convention: every artefact records its
  pipeline digest, its driver's digest, the full configuration (model, temperature, fuzz
  seed, blacklist threshold) and toolchain versions; fuzz campaigns are seeded, so two
  runs of the reentrancy class match on every field; `scripts/reproduce.py` regenerates
  every artefact; `solsmith doctor` says what a machine can and cannot run

**RQ1, at corpus scale.** Over all 143 SmartBugs contracts the pipeline verifies
**92 repairs with the exploit demonstrably closed**, every one at `T2_FUZZ`:

<!-- BEGIN GENERATED: funnel -->
```
discovered 143 -> parsed 140 -> compiled 139 -> planned 137 -> patched 103 -> verified 103
```

Of the 103 verified, **92 are repairs** -- an exploit demonstrated on the original and closed by the patch -- and 11 verified on a gas optimisation alone.
<!-- END GENERATED: funnel -->

94 exploits demonstrably closed, 128 findings resolved.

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

That is with the *deterministic* patcher — a rule-based test double that is explicitly
not a contribution — so `patcher no-op` is still the dominant rejection (RQ4a in
docs/RESULTS.md has the count). The
number rose from 10 to 63 by September without touching patch generation at all: the
binding constraint was the verifier's ability to *pose* the adversarial question and to
pose it against the right contract, not the patcher's ability to answer it. October's
rise to 73 is mostly the same story -- an actor that had been calling a call that paid no
one an exploit, a gas-starved test frame, a measurement that lost eight contracts before
any patch -- plus three new rules (a reentrancy mutex, a cached array length, `constant`
state variables). Evaluation 3's rise to 77 is four contracts gained and none lost: an
owner introduced where there was none (`simple_suicide`, `lotto`), access control proposed
for a delegatecall to a caller-chosen address with an actor that sees the takeover
(`proxy`), and a guard on `--` with an actor that sees an underflow by wrap
(`arbitrary_location_write_simple`). The rise from 81 to 92 is the audit of the oracle and
what it made possible (`docs/BUILD_ORDER.md` §14): an actor that can question a payment to
someone other than itself, a contract-agnostic test for an overflow past a bound, which is
how `BECToken.batchTransfer` is now shown and closed, and a pattern for uninitialised
storage pointers.

The single most useful diagnostic came from splitting one label in two. "Exploit not
closed" conflated *the patch did not work* with *no actor could test it*, and counting the
second as the first charges the patcher for the actor's blind spots. Separated, the
corpus reads **188 undecided rounds against 30 refuted** -- the undecided bucket is the
largest by far, and it is where the remaining work is: rounds an actor could not drive to
the bug, not repairs shown to be wrong.

An earlier revision of this file claimed the refuted bucket was *empty*. It was not; the
blindness flag was being set by any one actor of several failing to reach the bug, so
rounds where another actor robbed the original and the patch failed to stop it were filed
as undecided. A verifier that never refutes anything should have read as suspicious
rather than reassuring.

**Rule library against the model, both arms over the same 143 contracts.** The
rule-based patcher verifies 119 of 354 attempts (**34%**); the LLM verifies 131 of 634
(**21%**). The model attempts 1.79x as often and repairs 29% fewer -- 65 contracts against
92; most of its extra verified rounds are gas rewrites that survive on their own. It does
not lose on faithfulness: **11 of its 634 patches changed observable behaviour on
honest input**, and a further 27 locked an honest caller out, while still silencing the
detector — against the rule-based patcher's 5 and 22. A system that verifies with a static
analyser ships all of them. Where the model loses is earlier and later in the funnel:
143 of its patches do not compile, against none, and 254 of its rounds end undecided,
against 188.

*The arms match.* Both were measured on one pipeline revision, the final one (0a9061b4,
November 2026) -- seeded, single-threaded fuzzing, a 2700s per-contract limit,
`gemini-flash-lite-latest` at temperature 0 (an alias: the artefact records the name
requested, not the model it resolved to) -- and each artefact records that configuration.
No contract the rule library repaired at Evaluation 3 was lost. The model, which does not
reproduce run to run, gained thirteen repairs and lost seven.

An earlier revision of this file said the model "earns its place, and narrowly", on a
verified set that was then a strict superset of the rule library's. It is not one now:
counted by repairs, 64 contracts are repaired by both, 28 by the rule library alone and
one by the model alone. The reversal is not the model getting worse — before
`select_target`, the subject of a repair was whichever contract was declared first in the
file, and a model that rewrites the whole file sometimes repaired the right one by
accident. What the model still buys is reach: no-ops fall from 389 to 154, and the
contract it repairs alone (`0x7541b76c`, U_BANK) has its state write inside the call's
success branch, a shape the deterministic CEI rule correctly refuses to touch.

**RQ3, what a detector-based verifier would ship.** Equivalence is checked after the
compile, the author's tests and the Slither delta, so a round rejected on equivalence
grounds had already passed everything prior work checks. Counting those:
**a detector-only verifier ships 338 patches from the rule library, 30 of them refutable,
and 431 from the model, 44 of them refutable.**

Of the rule library's 30, 22 lock an honest caller out, 5 change what honest users see and 3
are vacuous. Earlier revisions of this file reported 50 of 74 as vacuous, and that was the
oracle's defect: most of those rounds were harnesses that never ran (`docs/BUILD_ORDER.md`
§14). The larger number is 188: rounds that pass every detector-level check, where no actor
could show an exploit on the original. A detector-only verifier ships them as fixed, and
this system records them undecided. Of the 338, it accepts 119, each demonstrated.

**RQ4b, component ablations.** `scripts/run_ablation.py` runs the corpus once per arm,
each disabling one mechanism and nothing else. Without the planner the reentrancy class
loses **12 of its 26 repairs**, and they are exactly the twelve functions security-first
composition loses in RQ2: the storage cache, applied on top of an overflow guard, rewrites
the guard's read to a stale value. Without the outer loop, a detector-only acceptance ships
**17 patches the oracle refutes** on the unchecked-call class, each of which compiles, passes
the author's tests and satisfies Slither, plus 75 it cannot judge. Without the precondition
filter nothing is lost but work: 156 rounds against 70, and 71 lock-outs a lock-out
follow-up recovers from. `no_code_rag` removes an input the rule library never reads, and
`no_symbolic` is null on the reentrancy class because tier 3 runs only on STRICT rounds and
that class's acceptances are repairs; on the whole corpus tier 3 settles 13 accepted rounds
and refutes one the fuzzer passed.

The metric that follows is **survival rate, not repair count**. A stronger model raises
the denominator; only a more faithful one raises the ratio. See `docs/EXPERIMENTS.md`
for the funnel, the per-class table and the caveats.

### The graph, live

`scripts/graph_report.py`, against the loaded database:

```
code-layer nodes  211,893      code-layer edges  428,904
    Function       97,013          DECLARES       97,013     WRITES      70,217
    StateVar       81,506          READS          92,773     CALLS       32,764
    Contract       21,562          OWNS           81,506     GUARDED_BY  29,539
    Modifier       11,812                                    INHERITS    25,092

pattern-layer nodes  77        pattern-layer edges  76
    Precondition 23, Pattern 18,   REQUIRES 22 | ESTABLISHES 10 | CONFLICTS_WITH 6
    SecurityProperty 8,            MAY_VIOLATE 3 | ENABLES 2 | SUBSUMES 1
    Instance 28                    FAILED_IN 4 | EVIDENCE_FOR 28

TOTAL  211,970 nodes   428,980 edges
```

The headline figure elsewhere in this README is the **code layer** (211,893 / 428,904),
not the total. The total moves: `record_failure` and `record_success` `MERGE` a
`Precondition` node for any context they are handed, so the pattern layer grows by a few
nodes and edges as the feedback mechanism runs. Quoting a total as a fixed number is how
the same graph came to be described as 211,941 in one paragraph and 211,937 in another.

The same command prints a sample of the edges that make it a graph rather than a table:

```
gas.storage_to_memory_cache -MAY_VIOLATE-> reentrancy_safe  when ['has_external_call']
gas.storage_to_memory_cache -MAY_VIOLATE-> cei_compliant    when ['has_external_call']
Instance -EVIDENCE_FOR-> gas.storage_to_memory_cache: runtime=-188 deploy=+400 tier=T2_FUZZ
```

And the edges are walked, not just stored — the busiest neighbourhood in the corpus,
via `GraphStore.function_context`:

```
CLRSToken.CLRSToken()  (61 edges)
    state  uint256 totalAllocatedToBONUS, address COMPANY_STAKE_5, uint256 maxIcoSupply,
           mapping(address => uint256) balanceOf, ...
    calls  allocateAdvisorTokens(), safeAdd(uint256,uint256), burnTokens(uint256),
           ERC20Token(string,string,uint8), safeSub(uint256,uint256)
```

`ERC20Token(string,string,uint8)` is declared by a *base* contract; it resolves through
`INHERITS`, which is where roughly half of all internal calls in this corpus go.

**Contextual blacklisting, measured.** Two `PATCH_VACUOUS` rounds on
`gas.short_circuit_ordering` wrote a `FAILED_IN` edge with count 2. `failure_penalty`
then returns **0.333 in that precondition context and 1.0 in a different one** — the
failure is attached to the structural context it occurred in, not to the pattern
globally. That is the distinction from GasAgent's flat blacklist, and it is the
self-improvement mechanism working rather than described.

Four bugs found by pointing a real database at this code:

1. **`GuardedViolation` dataclasses were passed straight to Cypher.** `upsert_pattern`
   fed `may_violate` in as an edge target; the driver takes primitives and lists of
   primitives and nothing else, so the pattern layer could never load at all. The guard
   is now an edge property, which is also what makes the `when` clause queryable.
2. **`upsert_code_graph` did one round trip per node.** Loading 1,819 functions took
   minutes; SCPatcher's 5,000-contract graph would be far worse. Batched with `UNWIND`,
   grouped by label and relationship type: **1,819 nodes in 2.9 s**.
3. **The two ESS paths disagreed by 2x** — 260.6 from the priors file against 130.3 from
   the graph, for the same evidence. Version weighting is a *weighted median*: matched
   observations are duplicated before the median is taken. Multiplying the finished score
   instead inflates the estimate rather than shifting which observation sits in the
   middle. Priors also had to record a compiler version **per observation**, as
   `Instance` does — one version for the whole prior makes the weighting unreachable,
   since duplicating every observation equally never moves a median.
4. **The edge loader matched endpoints without a label.** `MATCH (a {id: row.src}),
   (b {id: row.dst})` reads as the obvious way to join two nodes by id, and Cypher can
   only use an index when the label is known. The planner emitted `AllNodesScan` x
   `CartesianProduct` — **24 billion estimated rows for one 1,000-row batch** against a
   220k-node graph — and the load took the database down after exactly 1,000 edges. The
   endpoint labels were already declared in `schema.RELATIONSHIPS`; reading them from
   there collapses the plan to two `NodeUniqueIndexSeek`s. `EXPLAIN` on both forms is the
   whole diagnosis, and it takes a second:

   ```
   label-free   AllNodesScan est=2.4e10  →  CartesianProduct est=1.2e9
   label-aware  NodeUniqueIndexSeek est=10 x2
   ```

## Verification that does not care what Solidity version you wrote

The differential harness imports `forge-std`, which floors at **0.8.13**, and Solidity
refuses to compile one unit spanning incompatible pragma ranges. So a harness that
imports the contract's *type* cannot be built for anything older — and **142 of the 143
SmartBugs contracts are 0.4.x**. The verification tier, which is the core contribution,
was structurally inapplicable to essentially every contract in every real vulnerability
dataset.

The harness never needed the type. Every interaction already goes through
`address(x).call(abi.encodeWithSignature(...))`; only `new Orig(...)` required it. Older
contracts are now compiled by their own solc and deployed from **raw creation bytecode**,
with the harness holding plain addresses. Equivalence is defined over the ABI, so any two
contracts can be compared regardless of what they are written in.

On `SmartBugs/reentrancy/simple_dao.sol` — a 2016-era contract in Solidity 0.4.2, against
a hand-applied CEI fix:

```
[PASS] testAdv_withdraw()              original drained, patched not
[PASS] testDiff_donate(address)        (runs: 256)
[PASS] testDiff_queryCredit(address)   (runs: 256)
[PASS] testDiff_withdraw(uint256)      (runs: 256)
```

Getting there required fixing two more things, both of which had made correct repairs
look vacuous:

**The adversarial actor could only call no-argument functions.** Real vulnerable
contracts overwhelmingly take arguments — `SimpleDAO` exposes `donate(address)` and
`withdraw(uint256)` — so the actor fell back to `deposit()`/`withdraw()`, every call
reverted, no exploit was demonstrated, and the loop rejected the fix. Payloads are now
built from the ABI, filling `address` with the attacker's own address and `uint` with the
amount it deposited, which is what a real exploit would pass.

**The exploit oracle counted a call that merely returned.** After that fix the harness
swung to the opposite error and reported the *patched* contract still exploitable — the
re-entrant `withdraw` hits a balance guard that now fails, does nothing, and still returns
`true`. Success is now **economic**: the attacker exploited the contract iff it ends up
holding more than it put in. That needs no per-contract knowledge, works on any version,
and is the definition that actually matches the threat.

## Browser interface

```bash
python -m solsmith.cli serve      # http://127.0.0.1:8000
```

Paste a contract, press Optimise, and watch the pipeline run: scaffold, baseline
measurement, per-function planning, retrieval, verification, diff. Each function shows
its plan, **every pattern that was excluded and the precondition that excluded it**, the
exemplars retrieved from the knowledge graph, and the tier the result was verified at.

Stages stream over Server-Sent Events because a run takes tens of seconds and a spinner
over that much silence tells the user nothing about a pipeline whose entire argument is
*what it checked*.

Bound to localhost with no option to change it: the endpoint compiles and executes
contract code the caller supplies. That is the tool doing its job, and it is also
arbitrary code execution, so it must not face a network.

## The tool: any contract in, a verified contract out

```bash
solsmith optimise MyContract.sol -o MyContract.optimised.sol
```

One `.sol` file. No project, no tests, no configuration. On a contract the system had
never seen:

```
── optimise Treasury.sol ──────────────────────────────────────────────────────
  rejected  Treasury.deposit()             gas.short_circuit_ordering  STRICT
            patcher returned the source unchanged
  accepted  Treasury.payout()              vuln.cei_reorder      CONDITIONAL
            +0 runtime   tier=T2_FUZZ   exploit-closed
  accepted  Treasury.utilisation(uint256)  gas.storage_to_memory_cache  STRICT
            -188 runtime  tier=T3_SYMBOLIC

  2/3 rounds accepted, -188 runtime, +600 deploy, findings 5->3
  resolved  reentrancy-benign, reentrancy-eth
```

The external call moved after the state writes; `totalCredits` was hoisted only in the
view function where hoisting is safe. Both changes verified before they were written out,
and the rejected round left the source untouched.

### Why "no test suite" is the interesting part

`docs/EXPERIMENTS.md` lists test-suite availability as the first threat to validity:
requiring one biases any eval set toward well-engineered repos that are already
gas-conscious. Prior work inherits that constraint — SolAgent's inner loop *is* the
author's test suite, so a contract without tests cannot be processed at all.

Here the differential harness **is** the test suite, synthesised from the ABI. Correctness
is established against the user's own original contract rather than against tests they
never wrote, which is the stronger relation anyway: passing the tests an author happened
to write is much weaker than behaving identically to the code that was already there.

That inverts the usual dependency. Instead of *"bring tests and we will preserve them"*,
it is *"bring a contract and we will prove we did not change it"* — and it is what lets
the eval set be drawn from arbitrary Etherscan contracts rather than from the small,
unrepresentative population that ships a Foundry suite.

### Four generality bugs this exposed

The pipeline worked on the benchmark fixtures and failed on the first unseen contract, in
four ways that all looked like legitimate rejections rather than defects:

1. **The KG-RAG half was never connected to the LLM.** The corpus, GUF, clone dedup, k-NN
   and three-stage reranking were all built, and `PatcherAgent`'s prompt had no reference
   block — the model saw a plan and a contract but never the corpus evidence behind them.
   It was retrieval-augmented in name only.
2. **The adversarial actor hardcoded `deposit()` / `withdraw()`.** Against a contract
   whose functions are `stake()` and `payout()`, every attacker call reverts, no exploit
   is demonstrated, and the harness reports `adversarial_divergent = False` — which the
   loop correctly reads as "this repair is vacuous" and rejects a perfectly good fix. The
   signatures now come from the ABI.
3. **No tests meant no gas column.** `forge snapshot` reports gas per *test*, so a
   suite-less contract measured `affected=0/0` and every optimization was rejected for
   "no gas improvement" regardless of what it saved. A synthetic per-entrypoint probe is
   now generated once, before the baseline, and held fixed across the comparison.
4. **"No tests found" was read as a test failure.** `forge test --json` emits plain text
   rather than JSON when a project has no tests, so the parse failure became a synthetic
   failing test and rejected every round of every suite-less run.

Each of these produced a *plausible* rejection, which is the hardest failure to notice in
a tool whose job includes saying no.

## Tier 3 is live: proofs, not just samples

`halmos` runs the differential harness's `check_*` functions symbolically, so a pass is a
proof over the whole input domain rather than a sample of it. On the storage-caching
patch to `Vault.ratio`: **3 obligations proved in 7.8 s**, and `t3_share = 1.0` in the
pipeline. None of SCPatcher, GasAgent, SolAgent or Heimdallr does symbolic verification
at all — T2 alone already exceeds them.

This replaced the bytecode-equivalence framing the module was first written around.
Proving the *same obligation the fuzzer samples*, on the same deployed pair, means a T3
pass strictly strengthens T2; comparing two whole runtime blobs instead conflates
constructor layout, immutables and storage packing with the behaviour under test.

### Two silent holes in the oracle, found by testing it against a known-bad patch

A verifier that only ever says HOLDS is worthless, so the oracle was pointed at a patch
already proven wrong by the author's own test suite. It passed. Twice.

**1. `compare_events` was declared and never implemented.** `ComparisonPolicy` defaults it
to `True`; no generated test looked at a log. This is not an edge case — caching a state
variable that is written later in the same function leaves storage *and* returndata
identical and changes only what is emitted. That is precisely the antagonistic pair this
project is about, and both the fuzzer and the symbolic tier waved it through.

**2. STRICT harnesses never seeded state.** Seeding was wired into the CONDITIONAL
template only. On any contract whose entrypoints guard on prior state, every call
reverted identically in both variants and the harness reported equivalence **without ever
reaching a divergent path**. A vacuous pass is indistinguishable from a real one in the
report, so this silently weakened every STRICT result.

With both fixed, the oracle separates them:

```
Staking.claim (KNOWN BAD)   verified=False  T2_FUZZ=VIOLATED
                            counterexample: event data divergence
Vault.ratio   (KNOWN GOOD)  verified=True   T2_FUZZ=HOLDS | T3_SYMBOLIC=HOLDS
```

The lesson generalises past this codebase: an equivalence oracle should be validated on
patches known to be wrong, not only on patches known to be right. Every check here passed
the positive case throughout.

## RQ2 answered: sequential composition is lossy

The README opens by claiming optimizations and repairs are antagonistic and that running
the two tasks in sequence does not resolve it. That is now measured rather than asserted.

`bench/staking`'s `claim()` is simultaneously a storage-caching candidate and a CEI
violation. Five arms, identical patcher, identical pattern library — the only variable is
whether cross-family edges are consulted:

| arm | tests | runtime gas | Slither high/med |
|---|---|---|---|
| `joint` | **7/7 ok** | **−88** | 1 → 0 |
| `gas_first` (GasAgent→SCPatcher) | 6/7 **BROKEN** | +0 | 1 → 0 |
| `vuln_first` (SCPatcher→GasAgent) | 6/7 **BROKEN** | +0 | 1 → 0 |
| `gas_first_guarded` | 6/7 **BROKEN** | +0 | 1 → 0 |
| `vuln_first_guarded` | 7/7 ok | −88 | 1 → 0 |

The gas pass hoists `totalStaked` into a local; the repair pass moves the state writes
ahead of the external call; the surviving `emit` then reports the pre-decrement total
forever. Each rewrite is correct in isolation. Together they are wrong.

**Every arm reports 1 → 0 findings.** Slither calls all five a success, including the
three that ship a broken contract — so a detector-based verifier cannot tell them apart.
That is SCPatcher's stated Threat to Validity, reproduced as a number.

**The two edge types are not redundant.** `gas_first_guarded` keeps `MAY_VIOLATE` and
still breaks: you can only violate a property the function *currently holds*, and before
the repair runs there is nothing to protect. `CONFLICTS_WITH` is what makes `joint`
correct in both orders.

**Control:** the same five arms on `bench/vault`, where the patches land on different
functions, are identical (8/8, −188, 1 → 0). Sequential is lossless when nothing
interacts — so this is a property of the interaction, not of the baseline code.

Caveat worth keeping in the thesis: one contract, one antagonistic pair, a rule-based
patcher. This establishes that the loss is real and reproducible, not how often it
happens.

Frequency now has a first answer, from a real model over a real corpus: of 86 LLM patches
on the reentrancy class, **37 changed observable behaviour while still silencing the
detector**. The interaction above is not a curiosity constructed to make a point — it is
the common case, and the only reason it is visible here is that something checks
behaviour rather than detector output.

## Measurement, validated

`docs/BUILD_ORDER.md` step 2 forbids trusting any automated gas number until a
hand-applied optimization with a predictable effect reproduces. `scripts/validate_measurement.py`
is that check. Caching `Vault.ratio`'s repeated `totalDeposits` read:

```
tests   8/8 -> 8/8
deploy  371249 -> 371649
delta   deploy=+400 runtime=-188 total=-364 affected=3/8 regressions=1
    -188  VaultTest:testFuzz_ratio_depends_only_on_x_and_total(uint96,uint96)
    -188  VaultTest:test_ratio_matches_formula()
     +12  VaultTest:test_ratio_is_zero_on_empty_vault()
```

Two warm SLOADs saved on the path that reaches the cache, ~12 paid on the early return
that loads a value it never reuses. **Deployment cost rose while runtime fell** — on the
very first optimization measured. GasAgent reports deployment only and would score this
as a regression; that divergence is no longer a claim in this README, it is a number.

### Four bugs the first real measurement found

None of them raised an exception, which is the point: each produces a plausible-looking
number that is wrong.

1. **`forge snapshot` wrote nothing.** The output path was passed relative while the
   subprocess ran with `cwd=root`, so forge resolved it against itself. `snapshot()`
   returned `{}` and every gas delta was empty.
2. **Fuzz tests were silently dropped.** They report `(runs, μ, ~)`, not `(gas: N)`. The
   regex matched only the latter — discarding exactly the tests whose gas you most want.
   They are now recorded at the **median**, not the mean, because the mean's tail moves
   with the fuzz seed.
3. **`runtime_delta` was a median over the whole suite.** A patch touches one function
   and leaves most of the author's tests untouched, so the median is structurally 0. The
   Vault optimization above measured `+0` and `improved == False` — the dual loop
   rejected a correct optimization as `GAS_REGRESSION`. It now medians over *affected*
   tests and reports `total_delta` alongside.
4. **`deploy_gas` swallowed every failure into `None`.** Forge answers `inspect` from the
   build cache, and an incremental rebuild omits `evm.gasEstimates` entirely — `null` for
   a contract that compiles fine. Since a missing value renders as `deploy=n/a`, a broken
   toolchain read exactly like a patch that changed nothing.

Two more surfaced in code that had never run: `Function.external_calls_as_expressions`
returns an empty list on Slither 0.11, so `extract.py` reported **zero external calls for
a function whose body is `msg.sender.call{value: amt}("")`**; and
`crytic_compile.compiler_version` moved onto compilation units in 0.4.

## The dual loop, running

```
Vault.deposit():      plan=['gas.short_circuit_ordering']    mode=STRICT
    round 1: PATCH_VACUOUS
Vault.withdraw():     plan=['vuln.cei_reorder']              mode=CONDITIONAL
    round 1: ACCEPTED | mode=CONDITIONAL tier=T2_FUZZ benign_equiv=True
                        adversarial_divergent=True
Vault.ratio(uint256): plan=['gas.storage_to_memory_cache']   mode=STRICT
    round 1: ACCEPTED | deploy=+400 runtime=-188 total=-364 affected=3/8
                      | mode=STRICT tier=T2_FUZZ benign_equiv=True
→ sepr=0.0  cepr=1.0  jor=1.0
```

`adversarial_divergent=True` is the existential half of CONDITIONAL equivalence holding
on real EVM execution: the original Vault falls to the generated reentrancy attacker and
the CEI-reordered one survives it. No prior system asserts this.

Three findings from getting there.

**A STRICT round that changes nothing was banked as a success.** `REPAIR_VACUOUS` existed
for repairs; optimizations had no analogue, so a patcher returning the source unchanged
passed every check — trivially equivalent, no new finding, no gas regression. Now
`PATCH_VACUOUS`.

**The inner loop tested the unpatched contract.** Nothing wrote the candidate source to
disk before `n_inner` compiled and ran the tests, so every round passed its build and
tests for the trivial reason that the patch was never applied. Patch persistence is now
an explicit `persist` collaborator invoked between PATCH and the inner loop.

**A reentrancy repair cannot be shown non-vacuous unless the harness models a victim
with funds at risk.** Seeding the target with `vm.deal` moves balance without touching
accounting; re-entering against a balance the attacker funded alone makes
`totalDeposits -= amount` underflow, the outer frame reverts, and the exploit unwinds
itself. The harness reported *"original was not exploitable"* and the loop rejected a
correct CEI reorder. Seeding now goes through the contract's own payable entrypoint.

### Two design bugs that only appeared once it ran on real code

Both are recorded because they are the kind of thing a design document cannot surface.

**1. `MAY_VIOLATE` was too blunt.** The edge fired unconditionally, so storage caching
was refused on *every* function holding `reentrancy_safe` — including pure `view`
functions with no external call, where the rewrite is unambiguously safe and most
worthwhile. The edge now carries a guard:

```json
"may_violate": [
  {"property": "reentrancy_safe", "when": ["has_external_call"]}
]
```

A cached SLOAD can only go stale if control can re-enter, which requires an external
call. Without one, no tension exists. Unguarded tension edges destroy most of the
optimization surface.

**2. Patterns have scope.** `immutable_or_constant`, `struct_packing` and
`bitmap_role_packing` rewrite *declarations*, not function bodies. Retrieved per
function, they proposed the same edit once per function in the contract. Patterns now
carry `scope: FUNCTION | CONTRACT` and declaration rewrites are planned once via
`retrieve_contract`.

## The code layer, and what building it showed

`kg/corpus.py` + `kg/embed.py` + `retrieval/rag.py` implement SCPatcher sec 3.1–3.2:
Slither triples, Type-2 clone groups, Global Usage Frequency, a 768-d vector index, and
Algorithm 1's three rerank stages (syntactic filter → `S_sem / ln(f + ε)` → clone dedup).

Two design points worth defending in the thesis.

**GUF and measured evidence are not competitors.** The README above says we replace GUF
with measured gas evidence, and for *patterns* that stands. But the code layer retrieves
*exemplars*, where no measurement exists and popularity is the only signal available.
They answer different questions and both belong in the graph.

**ε in Eq. 2 is load-bearing and the paper does not give it.** At ε = 1e-9, a function
seen once scores `S_sem / ln(1 + 1e-9)` — nine orders of magnitude worse than a
duplicated one, so a unique perfect match ranks below every piece of boilerplate in the
corpus. We use ε = 1.0 and expose it.

### Trust rescoring, finally observable

With GUF meaningful, SCPatcher's Eq. 2 does visibly what the paper claims. Retrieving for
`Vault.ratio(uint256)` — an arithmetic function:

```
1. High  freq=890  d=0.992 → 0.146   SafeMath.mul(uint256,uint256)
2. Low   freq=10   d=0.979 → 0.408   PlayerBook.getPlayerLAff(uint256)
3. Low   freq=2    d=0.931 → 0.848   KillFish.valueToShare(uint256)
```

`SafeMath.mul` is the **farthest** candidate semantically and still wins, because
`S_sem / ln(f + ε)` rewards 890 independent reuses. For an arithmetic function that is
the right exemplar, and it is the correct answer for a reason the encoder alone could not
have produced. At max GUF 31 every candidate scored Low and the term did nothing.

### The code layer is a graph, not a bag of nodes

Until recently the code layer held ~100k `Function` nodes and **zero edges** — `cli.py`
called `upsert_code_graph(nodes, [])` literally. `schema.py` declared the whole
vocabulary and `extract.py` computed it, but the ingestion path the CLI actually uses
produced none of it, and there were no `Contract` or `StateVar` nodes for edges to
attach to. The honest answer to *"what makes this a knowledge graph rather than a vector
store?"* was: nothing.

Ingestion now emits the full vocabulary:

```
Contract -DECLARES-> Function        Function -READS->      StateVar
Contract -OWNS->     StateVar        Function -WRITES->     StateVar
Function -CALLS->    Function        Function -GUARDED_BY-> Modifier
Contract -INHERITS-> Contract
```

`CALLS` then spent a while producing **zero edges** — a subtler version of the same
failure. Slither used to yield callee `Function` objects from `internal_calls` and in
0.11 yields the call *operations*, which carry the callee on `.function`. The extraction
read `c.full_name` behind a `hasattr` guard, so on the installed version every call
silently became nothing: the relation was declared in the schema, traversed by
`function_context`, documented here, and empty. The corpus loaded 97k functions and not
one `CALLS`.

The lesson is about the test, not the API. A test asserting `calls` is a list of strings
passes against an empty list. `tests/test_code_graph.py` names calls that *must* be found
— `ERC20.transfer` calls `_transfer` — which is the only kind of assertion that could
have caught this.

`CALLS` resolves against the declaring contract and then its bases, in C3 order — the
same lookup Solidity performs, which is why `INHERITS` is in the vocabulary. Resolving
only within the declaring contract drops roughly half of every internal call in modern
Solidity, because the inherited helper (`_msgSender()`, `_update()`) is the idiom: on the
ERC20 subtree, 49% of callees resolved before following bases and **72%** after.

It is *not* resolved by name across the corpus. A cross-contract call is an external call
with different semantics — already recorded as the `n_external_calls` fact — and an edge
to whichever of the 21,562 contracts happened to share a name would be worse than none.

**And the edges are traversed, not merely stored.** `GraphStore.function_context` walks
`READS`/`WRITES`, `GUARDED_BY` and `CALLS` for each retrieved exemplar, so the prompt
carries the state declarations and guards around a function rather than a bare body:

```
Ref 1: [Trust: High | Freq: 890] SafeMath.mul(uint256,uint256)
   touches state: uint256 public totalSupply
   guarded by: onlyOwner
   calls: assert(bool)
```

SCPatcher's Figure 2 shows the function body alone. Whether a withdrawal is guarded, and
by what, is a fact about its *neighbourhood* — which is the argument for holding this in a
graph at all. Traversal happens only for the final K: walking fifty candidates to discard
forty-seven would be wasted queries.

### Corpus scale: what makes GUF a real signal

The code layer is built from three corpora, and the third is what makes SCPatcher's trust
signal work at all:

| corpus | files | role |
|---|---|---|
| OpenZeppelin | 226 | correct modern idiom |
| SmartBugs-curated | 143 | **vulnerability-class labels** — ground truth for retrieval eval |
| SmartBugs-wild (sample) | 5,000 | **real Etherscan contracts** — SCPatcher's own population |

**97,013 functions, 27,608 clone groups, max GUF 1,566.** Before the Etherscan sample the
corpus held 2,823 functions and the busiest construction appeared **31** times, which is
not a community-validation signal — it is a coincidence. At scale the graph surfaces
exactly what the premise predicts:

| GUF | construction |
|---|---|
| 1566× | `SafeMath.sub` |
| 1346× | `SafeMath.add` |
| 1068× | `SafeMath.div` |
| 890× | `SafeMath.mul` |
| 870× | `constructor() { owner = msg.sender; }` |

SafeMath and Ownable, found without being told they exist. That is the argument for
frequency-as-trust, and it is only visible above a few thousand contracts.

Ingestion is parallel (`--jobs`), because a Slither run costs about a second and a serial
walk over a real scrape is hours. `assign_trust` deliberately waits until every file is
in: frequency is *global* usage frequency, and a per-worker count would mean nothing.

**Scaling the corpus 37× left labelled retrieval quality intact** (P@3 0.677 → 0.679) and
improved the per-class lifts — reentrancy +0.575 → **+0.608**, time_manipulation +0.154 →
**+0.209** — because the encoder's IDF is now fitted over 104k documents rather than 2.8k.

### Retrieval measured on its own

`scripts/eval_retrieval.py` scores the retriever without an LLM downstream — something
SCPatcher never does, since their evaluation is end-to-end repair rate, which cannot
separate a good retriever from a capable model behind it.

**The first metric is near-tautological, and saying so matters.** Clone groups are defined
by the same token normalisation the TF-IDF encoder consumes, so token-identical functions
get identical vectors and distance zero. It checks the plumbing (R@1 = 1.000 for `tfidf`,
0.864 for `codebert`), not the ranking.

The corpus now carries **vulnerability-class labels** from SmartBugs, which gives a
relevance relation with no lexical shortcut: two reentrant withdrawals written by
different authors share almost no tokens. Precision@3 is reported against each query
class's own base rate, because with ten unevenly-sized classes a raw number is unreadable
— guessing the majority class alone scores 0.29 here.

| encoder | P@3 | chance | lift |
|---|---|---|---|
| `tfidf` | **0.667** | 0.290 | **+0.377** |
| `codebert` | 0.622 | 0.291 | +0.331 |

Per-class lift for `tfidf`, with the class size that produced it:

| class | n | lift |
|---|---:|---:|
| `unchecked_low_level_calls` | 417 | +0.280 |
| `reentrancy` | 168 | **+0.632** |
| `access_control` | 93 | +0.506 |
| `bad_randomness` | 93 | +0.439 |
| `arithmetic` | 45 | +0.317 |
| `denial_of_service` | 20 | +0.440 |
| `front_running` | 20 | +0.191 |
| `other` | 13 | +0.098 |
| `time_manipulation` | 12 | −0.012 |
| `short_addresses` | 3 | −0.002 |

**The sizes are shown because the bottom of that table should not be quoted.** P@3 over a
12-query class moves in steps of 1/36, and `short_addresses` has three functions in the
entire corpus — a "lift" computed over three queries is not a measurement. Only the top
four rows carry enough mass to compare.

That matters for reading the change against the previous run, which reported an aggregate
+0.387 and per-class reentrancy +0.575, arithmetic +0.553, bad_randomness +0.513,
access_control +0.431. Removing Slither's 7,713 synthesised constructors from the corpus
moved the aggregate by −0.010 — flat — while the two largest well-populated classes both
*improved*, reentrancy by +0.057 and access_control by +0.075. The classes that swung
hardest, `arithmetic` and `time_manipulation`, are the ones with 45 and 12 members.

**Hashed TF-IDF beats CodeBERT on the labelled task.** SCPatcher uses CodeBERT and never
validates that choice; here an off-the-shelf, un-fine-tuned CodeBERT is beaten by a
lexical baseline on the retrieval relation the repair task actually asks about. The likely
cause is the one the sentence-embedding literature reports for un-fine-tuned BERT
encoders — and note the two read different inputs: CodeBERT sees raw source with its
identifiers, while the lexical encoder sees the normalised token stream, so identifier
noise is removed before it can dominate.

Stated carefully: this says TF-IDF wins *on this corpus, at this metric*, not that lexical
retrieval is generally better. Vulnerability classes do correlate with idiom, so some
lexical signal exists — but it is available to both encoders, and only one of them uses it.

### The corpus was the bottleneck, and widening it fixed retrieval

Earlier, with OpenZeppelin alone, exemplars for `Vault.withdraw()` were unrelated under
*both* encoders (`EnumerableSet.clear`, `SafeCast.toUint184`). The diagnosis was corpus
coverage rather than encoder quality: only **12 of 1,819 functions (0.7%)** carried the
reentrancy shape, because OpenZeppelin is a curated library of *safe* primitives.

Adding SmartBugs raised that to **74 of 1,004 (7.4%)**, and the same query now returns:

```
1. Med  freq=5  ACCURAL_DEPOSIT.Deposit()    corpus/smartbugs/reentrancy/0x4320e6f8...
2. Med  freq=5  W_WALLET.Put(uint256)        corpus/smartbugs/reentrancy/0x7b368c4e...
3. Med  freq=3  PrivateDeposit.Deposit()     corpus/smartbugs/reentrancy/0x7a8721a9...
```

All three from reentrancy contracts. The corpus was the fix; the encoder was not.

Two things this required:

**Pragma-based compiler dispatch.** 142 of 143 SmartBugs contracts are Solidity 0.4.x, so
a 0.8-only toolchain silently ingests almost none of them — `tools/README.md` recorded
single-version pinning as a known limitation, and it turns out to be a corpus-shaping one:
it restricts any corpus to modern, already-audited library code, which is precisely the
population that has nothing to teach a repair system. `kg/corpus.py` now selects a
compiler per file from its pragma.

**An explicit label marker.** A corpus opts in with an empty `.labels` file declaring its
subdirectories to be class names. Labelling every corpus by directory instead looks
equivalent and is not — over a mixed corpus it turns OpenZeppelin's `ERC721`,
`governance` and `proxy` into "vulnerability classes", and the first run of this
evaluation reported a precision figure computed over categories that meant nothing.


### The two layers, joined  *(2026-11-20, after the thesis was tagged)*

Until this date the graph was two graphs in one database. The code layer held 97,013
real functions; the pattern layer held 19 patterns, the 24 preconditions that decide where
each applies, and 9 security properties. **Not one edge connected them**, so the graph could
not answer the question it exists for: where in real code does this pattern apply, and what
happened when it was tried? Exemplars were chosen by text similarity alone.

`scripts/kg_extend.py` joins them, using the pipeline's own fact extractor and precondition
evaluators on every corpus file. It modifies no existing node or edge:

```
(:Function)-[:SATISFIES]->(:Precondition)     293,522   87,061 of 97,013 functions
(:Function)-[:LACKS]->(:SecurityProperty)      14,160   a witness detector fired on it
(:Function)-[:APPLICABLE]->(:Pattern)         205,472   every REQUIRES precondition holds
(:Verdict)-[:ON]->(:Function | :Contract)         760   the campaign's oracle decisions
(:Verdict)-[:USED]->(:Pattern)                    468   patterns an accepted round applied
```

The verdicts are the oracle's own output kept as knowledge: both arms' accepted, refuted
(lock-out, benign divergence, vacuous), undecided and inconclusive rounds, which extract
to exactly the thesis figures (119 / 22 / 5 / 3 / 188 / 1 for the rule library). The
remaining 10,000 functions are bodiless or inherited copies the code layer skips by design.

What the joined graph answers, in one command:

```
$ scripts/kg_extend.py tour vuln.cei_reorder
  applies where   write_after_external_call
  in real code    8,722 functions satisfy every precondition
                  6,967 of them Slither flags as lacking reentrancy_safe or cei_compliant
  the oracle      accepted it in 53 rounds  (rules T2_FUZZ 26, llm T2_FUZZ 27)
      U_BANK.Collect(uint256)   seen 8x   [rules refuted; llm accepted]
```

**Checked against people, not just against Slither.** SmartBugs labels files by hand. Per
file, `LACKS` agrees on every reentrancy file (29/29), unchecked call (50/50) and timestamp
file (4/4), on 5/17 access-control and 4/8 randomness files, and on **none of 14 arithmetic
files**: `overflow_checked`'s witness, `integer-overflow`, is not a Slither detector, so
overflow can never be seen to fail statically. That is the gap the oracle's actors close,
and the reason BECToken's overflow repair leaves Slither's count at 27 -> 27.

**What it shows about the corpus.** `gas.unchecked_increment`, the signature 0.8 gas
pattern, applies to **44** real functions; `explicit_overflow_check` to 85,339. 99.2% of
the contracts are Solidity 0.4/0.5. The gas half has almost nothing modern to learn from.

**It changes no measurement.** Every pipeline query names its labels and relationship
types. Snapshots of `retrieve --neo4j`, `analyse --neo4j` and three `optimise --neo4j`
runs taken before and after the load are byte-identical, except one report list whose
order already varied run to run (`resolved`, built from a set). The pre-load graph is
saved as `.neo4j/backup/neo4j-20261120-thesis.dump`, and `kg_extend.py remove` restores
it exactly (checked: 211,999 nodes, 429,015 edges).

```bash
scripts/kg_extend.py bridge   # ~10 min, 2 workers; writes workdir/kg-v2/bridge.jsonl only
scripts/kg_extend.py load     # ~15 s; idempotent
scripts/kg_extend.py report
scripts/kg_extend.py remove
```

One trap, kept here because it cost a full load: corpus ingest hands Slither a compiler
*binary*, and fact extraction records the string it is given. Every function came back
with a path for its version, and no compiler-range precondition held anywhere. The bridge
records the version the binary names.


### Modern Solidity, in a second graph  *(2026-11-22)*

The bridge above showed the corpus's real limit: 99.2% of its contracts are Solidity
0.4/0.5. A second graph adds modern code beside the thesis graph, not inside it.
`corpus.assign_trust` computes reuse frequency over the whole corpus, so adding files
rewrites every existing function's GUF and trust tier: the cut points move from
High >= 535 / Med >= 55 to 789 / 162, and with them what the demo retrieves.

**Source.** One shard of DISL (ASSERT-KTH, MIT licence: 514,506 deduplicated mainnet
Solidity files on Hugging Face). Of its 30,000 files, 4,322 are Solidity 0.8 and import
nothing; 1,781 of those compile with the installed 0.8.36 (most of the rest pin an exact
compiler that is not installed). `scripts/disl_extract.py` selects them verbatim.

| | thesis graph | with modern code |
|---|---:|---:|
| Solidity 0.8 contracts | 161 | **7,128** |
| Solidity 0.8 functions | 1,770 | **70,253** |
| graph | 211,999 nodes / 429,015 edges | 323,972 / 695,733 |
| `gas.unchecked_increment` applies to (0.8 code) | 44 | **1,807** |
| `gas.bitmap_role_packing` (0.8 code) | 0 | 28,225 |
| `vuln.cei_reorder` (0.8 code) | 21 | 9,047 |
| top-3 exemplars for the five 0.8 fixtures that are 0.8 code | **1 of 65** | **31 of 60** |
| clone retrieval R@1 / MRR (`eval_retrieval.py`, 500 queries) | 0.998 / 0.998 | 0.998 / 0.999 |
| labelled P@3 (same vulnerability class) | 0.667 | 0.664 |

`Vault.withdraw()` used to retrieve a Solidity 0.5 lock contract and now retrieves
OpenZeppelin's `Address.sendValue`; `Roles.setMinter(address,bool)` retrieves a 0.8
setter of the same shape. Retrieval over the legacy vulnerability classes is unchanged
within noise, so the modern code is gained without diluting what was there.

What it does not change: `gas.custom_errors` still applies nowhere, because it requires
`no_offchain_revert_consumer`, a manifest flag only a person can assert. The second graph
has no `Instance` or `FAILED_IN` evidence (those come from measured runs), and nothing in
the thesis or the demo reads it. One caution before it ever backs a live demo: these are
real mainnet contract names, and some would be awkward on a projector.

```bash
workdir/tools-venv/bin/python -I scripts/disl_extract.py <shard.parquet> workdir/kg-modern/corpus/disl
scripts/kg_modern.py server start          # bolt 7688 / http 7475, localhost only, no auth
scripts/kg_modern.py ingest && scripts/kg_modern.py index && scripts/kg_modern.py graph
NEO4J_URI=bolt://localhost:7688 scripts/kg_extend.py --work workdir/kg-modern bridge   # then load
scripts/kg_modern.py compare
scripts/kg_modern.py server stop
```

### Exemplars that show the fix  *(branch `next`, 2026-11-23)*

Nothing in the pipeline read the bridge layer. Its first reader is the patch prompt. SCPatcher
ranks exemplars by similarity and reuse, and the nearest neighbours of a reentrant `withdraw`
are other reentrant `withdraw`s, so the model was shown copies of the bug it was asked to
remove. `scripts/eval_exemplars.py` measures this without the model: it replays the planning
half of every first-pass SmartBugs round (685, of which 630 target a function) and scores the
three exemplars each round gets.

Two bugs came first, both in how the pipeline asked:

* **The query was often not the function.** `_function_source` needs the closing brace at a
  four-space indent. It returned exactly the target in 397 of 630 rounds; 130 sent the whole
  file, 52 ran past the function, 34 were another function, 17 were cut short. The query is
  now Slither's span by declaring contract, the same text the index stores.
* **The target was its own exemplar.** All 143 SmartBugs files are in the index, and the
  pipeline never excluded the query, so the function itself or a renamed copy took one of
  the three slots in 460 of 630 rounds. `search` had an `exclude_ids` whose comment said
  "never retrieve the query function as its own exemplar"; no pipeline caller passed it. The
  query's clone group is now excluded, which works for a user's file too.

Then the stage itself. Candidates are ranked first by whether they hold what the round
wants (the pattern's `ESTABLISHES`, plus what the target already holds) against the bridge's
`LACKS`; a function the bridge never analysed counts as unknown, not clean. Ties go to the
candidate that calls out when the target does, because a function that calls nothing is
reentrancy-safe without demonstrating anything. The paper's score decides the rest, and
nothing is dropped.

| SmartBugs rounds | thesis | query fixed | + properties | + call shape (`full`) |
|---|---:|---:|---:|---:|
| whole file sent as the query (of 630) | 130 | 0 | 0 | 0 |
| target or a renamed copy among the exemplars | 460 | 0 | 0 | 0 |
| exemplars lacking a property the round wants | 459 / 1,772 | 339 / 1,808 | 29 / 1,808 | 29 / 1,808 |
| repair rounds shown a non-vacuous demonstration (of 184) | 104 | 129 | 146 | **162** |
| repair rounds shown only exemplars that lack it | 61 | 34 | 5 | **5** |
| reentrancy class: non-vacuous demonstration (of 48) | 7 | 12 | 21 | **32** |
| reentrancy class: shown only reentrant code | 38 | 28 | 2 | **2** |
| reentrancy repairs: calling exemplars that write nothing after the call | 20 / 135 | 32 / 128 | 36 / 57 | **78 / 109** |
| exemplars carrying SmartBugs' `<yes> <report>` labels | 208 | 123 | 28 | 31 |
| median distance from exemplar to the function | 0.726 | 0.731 | 0.768 | 0.774 |

"Non-vacuous" means the exemplar holds every wanted property and calls out when the target
does. The last reentrancy row is the independent check. It uses the ingest's own reading of
each exemplar's control flow, which no ranking variant reads, and the share that orders its
call safely rises from 15% to 72%. Ranking by properties alone *lowers* the count of
CEI-shaped exemplars shown (23 rounds to 21) by promoting functions that call nothing, which
is why the call shape is part of the stage. The cost is similarity: the median exemplar is
6% farther from the function than with the query fix alone.

What this does not show is what the model then does with the exemplars. Only an LLM arm
measures that, and the rule library reads no exemplars, so `no_exemplar_properties` is the
full system there by construction. A matched check on the reentrancy class costs about 250
requests of the free tier's ~500 a day:
`scripts/run_ablation.py --corpus corpus/smartbugs/reentrancy --patcher llm --arms full,no_exemplar_properties --timeout 900 --out-dir rq4-exemplars`.

**A validity note on the thesis numbers.** Every SmartBugs file marks its vulnerable lines
with `// <yes> <report> CLASS`, and nothing strips the marker. So every LLM-arm prompt carried
the ground-truth label in the target source, and 208 thesis exemplars carried labels too.
Only the LLM arm can be affected, and in its favour; it still repaired 65 to the rule
library's 92.

```bash
scripts/kg_extend.py sidecar              # .kgindex/properties.jsonl from the bridge (1 s)
scripts/eval_exemplars.py replay          # plans every SmartBugs round; Slither, no fuzzing (~2 min)
scripts/eval_exemplars.py score           # four variants per round (~5 min)
```

## Provenance

Ideas taken deliberately, and cited in the code where used:

- **SCPatcher** (Li et al., 2026) — KG-RAG for contract repair. We keep the graph idea,
  replace Global Usage Frequency with measured gas evidence, and address the future work
  their Threats to Validity names: *"integrate dynamic execution and test cases to
  rigorously ensure semantic correctness."*
- **SolAgent** (Chen et al., 2026) — dual-loop refinement and the dynamic stopping rule
  (success / stagnation / oscillation), reused as-is. We reassign the loops: the outer
  becomes safety **and** equivalence.
- **GasAgent** (Zheng et al., 2025) — the gas task, the seed pattern taxonomy, and the
  head-to-head baseline. Their `bitmap_role_packing` is in our library, credited.
- **Heimdallr** (Hu et al., 2026) — function-dependency-graph clustering for
  context-preserving batching on large projects. Not built: `kg/extract.py` has the graph
  (`function_dependency_graph`), nothing calls it and nothing clusters. The cost precedent
  it sets for open-weight models (RQ6) is not measured either.
