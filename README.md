# SolSmith

Knowledge-graph-guided, dual-loop verified **joint gas optimization and security repair**
for Solidity.

M.Tech project skeleton. The core claim: post-generation contract refinement is a
*constrained optimization* problem, not a rewriting problem —

> minimise gas **and** eliminate vulnerabilities, subject to behavioural-equivalence
> constraints that differ per patch type.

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
  verify/      Forge runner, Slither delta, tiered equivalence, harness generator
  measure/     gas deltas, evidence feedback into the KG
  eval/        metrics (CPR/ERR/ORR + SEPR/CEPR/JOR), ablation + baseline registry
patterns/      seed library: 9 gas + 7 vuln patterns, 21 preconditions, 6 properties
scripts/       build_kg.py, run_pipeline.py, fetch_corpus.sh, eval_retrieval.py
docs/          BUILD_ORDER.md, EXPERIMENTS.md
```

## Quick start

Analysis needs only Slither and a solc — no database, no LLM, no API key:

```bash
pip install slither-analyzer
cd tools && npm install && export PATH="$PWD:$PATH" && cd ..   # solc-js shim, see tools/README.md

python -m solsmith.cli analyse fixtures/Vault.sol -v
python -m solsmith.cli frontier fixtures/Roles.sol --fn sweep
python -m solsmith.cli patterns
pytest -q                                                       # 64 tests
```

The code layer (KG-RAG) needs a corpus but still no database:

```bash
scripts/fetch_corpus.sh                                         # OpenZeppelin, ~226 files
python -m solsmith.cli index --corpus corpus                    # clone groups, GUF, vectors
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

The full loop additionally needs Neo4j and an LLM:

```bash
cp .env.example .env
docker compose up -d neo4j
python scripts/build_kg.py --init
python scripts/run_pipeline.py --project ./bench/vault --contract Vault
```

## Cold start — a real issue the smoke test surfaced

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

**Working end to end on real Solidity** (64 tests):

- solc-js shim so Slither runs without network access to the official binaries
- `FunctionFacts` extraction from the Slither IR — hybrid: detector-backed where Slither
  already has a detector, custom IR walks where it does not
- four hand-labelled fixtures covering the precondition surface
- constrained retrieval, conflict-graph planning, equivalence-mode selection
- the SCPatcher code layer: corpus ingestion, clone groups, GUF, both encoders,
  k-NN + three-stage reranking, and an intrinsic retrieval evaluation
- `solsmith analyse` / `frontier` / `patterns` / `index` / `retrieve` CLI

**Not yet built:** the measurement harness (needs Foundry), differential harness
synthesis, and the LLM patcher loop. `scripts/run_pipeline.py` still raises
`NotImplementedError` in `build_harness`. See `docs/BUILD_ORDER.md`.

**Written but never executed:** everything touching Foundry (`verify/forge.py`,
`EquivalenceVerifier._fuzz`, `measure/gas.py`, the generated harness Solidity) and
everything touching Neo4j (`kg/store.py`, `index --neo4j`). No `forge` and no running
database has yet been pointed at this code, so treat those paths as unverified.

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

### Retrieval measured on its own

`scripts/eval_retrieval.py` scores the retriever without an LLM downstream, using clone
groups as ground truth. On the 1,819-function OpenZeppelin corpus:

| encoder | R@1 | R@10 | MRR | chance | std/mean of pairwise distance |
|---|---|---|---|---|---|
| tfidf | 1.000 | 1.000 | 1.000 | 0.0036 | 0.096 |
| codebert | 0.810 | 0.988 | 0.877 | 0.0036 | 0.367 |

**Read this table carefully — it is close to tautological for `tfidf`.** Clone groups are
defined by the same token normalisation the TF-IDF encoder consumes, so token-identical
functions get identical vectors and distance zero. It is a plumbing check, not evidence
that lexical beats neural for repair retrieval. CodeBERT scoring *lower* is the same
artefact: it reads raw source, where the identifiers still differ.

The one directional result is the last column: CodeBERT separates documents ~4x better
relative to its own scale, which is what matters for ranking.

### The corpus is the real bottleneck

Retrieved exemplars for `Vault.withdraw()` are unrelated under *both* encoders
(`EnumerableSet.clear`, `SafeCast.toUint184`). That is not primarily an encoder failure.
Of the 1,819 corpus functions, **12 (0.7%) carry the reentrancy shape** and 17% make any
external call — OpenZeppelin is a curated library of *safe* primitives, so the exemplar
being searched for is largely absent. SCPatcher's 5,000 heterogeneous Etherscan contracts
exist to supply exactly that coverage. Widening the corpus is the fix; swapping encoders
is not.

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
  context-preserving batching on large projects.
