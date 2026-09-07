
## RQ4 -- component ablations

Corpus fixed, pattern library fixed, patcher = `deterministic`, **31 contracts**. Each arm disables one mechanism and nothing else.

| arm | planned | attempts | verified | vs full | unsound | undecided | conflicts | disabled |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `full` | 29 | 52 | 22 | -- | -- | -- | -- | (nothing) |
| `no_code_rag` | 29 | 52 | 22 | -- | -- | -- | -- | code_rag |
| `no_constraints` | 29 | 53 | 22 | -- | -- | -- | -- | constraints |
| `no_safety_edges` | 29 | 52 | 22 | -- | -- | -- | -- | safety_edges |
| `no_planner` | 29 | 52 | 22 | -- | -- | -- | 22 | planner |
| `no_outer_loop` | 29 | 52 | 27 | n/c | 13 | 17 | -- | outer_loop |
| `no_symbolic` | 29 | 52 | 22 | n/c | -- | -- | -- | symbolic |

`vs full` is the change in verified repairs against the complete system. `n/c` means **not comparable**: that arm checks less, so its `verified` column counts a weaker claim and the honest number is `unsound` instead -- patches it accepted that the full oracle **refutes**. `undecided` is held apart from that and never folded into it: those are patches the oracle could not judge, usually because no actor could exploit the original, and calling them refutations would let infrastructure failure inflate the finding.

* `no_code_rag`: **cannot differ under this patcher.** `DeterministicPatcher` ignores the `references` argument entirely -- it is a rule library, not a reader -- so removing the code layer removes an input nothing consumed. This arm needs `--patcher llm` to measure anything.
* `no_constraints`: same verified count, different work -- +1 attempted rounds; equivalence: exploit not closed +16; equivalence: actor blind (undecided) -16.
* `no_planner`: selected **22 antagonistic plans** -- pattern pairs the graph joins with CONFLICTS_WITH. RQ2 shows one such pair ships a broken contract that every detector calls repaired. **None of them changed an outcome here**, contract for contract: the mechanism fires and does not bite, because the patcher applied only one half of each pair. That is a fact about the rule library, not about the edges -- a patcher that can act on both halves is what makes this arm cost something, and RQ2 is where one does.
* `no_outer_loop`: shipped **13 patches the oracle refutes**. Every one compiles, passes the author's tests and satisfies Slither. A further 17 it accepted are undecided rather than wrong.
  * **10 are vacuous repairs** -- behaviour-preserving, detector silent, adversary still winning. Only the existential half of CONDITIONAL equivalence refuses these, and no prior repair system asserts it.
  * 3 changed observable behaviour on honest input, which the universal half catches.
* `no_symbolic`: **cannot differ on this corpus.** The full system reached tier 3 on 0 accepted rounds, because `symbolic_eligible` admits only functions with no loop and no external call -- and the external call is the vulnerability for reentrancy and unchecked-call, which is most of this corpus. The arm is sound and the corpus cannot exercise it.
