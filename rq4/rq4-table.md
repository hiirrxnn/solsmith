
## RQ4 -- component ablations

Corpus fixed, pattern library fixed, patcher = `deterministic`, **31 contracts**. Each arm disables one mechanism and nothing else.

| arm | planned | attempts | verified | vs full | unsound | undecided | conflicts | disabled |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `full` | 29 | 71 | 24 | -- | -- | -- | -- | (nothing) |
| `no_code_rag` | 29 | 71 | 24 | ±0 | -- | -- | -- | code_rag |
| `no_constraints` | 29 | 104 | 15 | -9 | -- | -- | -- | constraints |
| `no_outer_loop` | 29 | 71 | 29 | n/c | 2 | 35 | -- | outer_loop |
| `no_planner` | 29 | 70 | 17 | -7 | -- | -- | 38 | planner |
| `no_safety_edges` | 29 | 71 | 24 | ±0 | -- | -- | -- | safety_edges |
| `no_symbolic` | 29 | 71 | 24 | n/c | -- | -- | -- | symbolic |

`vs full` is the change in verified repairs against the complete system. `n/c` means **not comparable**: that arm checks less, so its `verified` column counts a weaker claim and the honest number is `unsound` instead -- patches it accepted that the full oracle **refutes**. `undecided` is held apart from that and never folded into it: those are patches the oracle could not judge, usually because no actor could exploit the original, and calling them refutations would let infrastructure failure inflate the finding.

* `no_code_rag`: **cannot differ under this patcher.** `DeterministicPatcher` ignores the `references` argument entirely -- it is a rule library, not a reader -- so removing the code layer removes an input nothing consumed. This arm needs `--patcher llm` to measure anything.
* `no_constraints`: **-9 verified** against the full system -- +33 attempted rounds; equivalence: honest caller locked out +57; equivalence: actor blind (undecided) -23; patcher no-op -18; equivalence: exploit not closed +17.
* `no_outer_loop`: shipped **2 patches the oracle refutes**. Every one compiles, passes the author's tests and satisfies Slither. A further 35 it accepted are undecided rather than wrong.
  * **1 are vacuous repairs** -- behaviour-preserving, detector silent, adversary still winning. Only the existential half of CONDITIONAL equivalence refuses these, and no prior repair system asserts it.
  * 1 changed observable behaviour on honest input, which the universal half catches.
* `no_planner`: selected **38 antagonistic plans** -- pattern pairs the graph joins with CONFLICTS_WITH. RQ2 shows one such pair ships a broken contract that every detector calls repaired.
* `no_planner`: **-7 verified** against the full system -- -1 attempted rounds; equivalence: exploit not closed +12.
* `no_symbolic`: **cannot differ on this corpus.** The full system reached tier 3 on 0 accepted rounds, because `symbolic_eligible` admits only functions with no loop and no external call -- and the external call is the vulnerability for reentrancy and unchecked-call, which is most of this corpus. The arm is sound and the corpus cannot exercise it.
