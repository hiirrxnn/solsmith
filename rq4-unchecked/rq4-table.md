
## RQ4 -- component ablations

Corpus fixed, pattern library fixed, patcher = `deterministic`, **52 contracts**. Each arm disables one mechanism and nothing else.

| arm | planned | attempts | verified | vs full | unsound | undecided | conflicts | disabled |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `full` | 51 | 148 | 44 | -- | -- | -- | -- | (nothing) |
| `no_outer_loop` | 51 | 136 | 51 | n/c | 17 | 75 | -- | outer_loop |

`vs full` is the change in verified repairs against the complete system. `n/c` means **not comparable**: that arm checks less, so its `verified` column counts a weaker claim and the honest number is `unsound` instead -- patches it accepted that the full oracle **refutes**. `undecided` is held apart from that and never folded into it: those are patches the oracle could not judge, usually because no actor could exploit the original, and calling them refutations would let infrastructure failure inflate the finding.

* `no_outer_loop`: shipped **17 patches the oracle refutes**. Every one compiles, passes the author's tests and satisfies Slither. A further 75 it accepted are undecided rather than wrong.
  * **1 are vacuous repairs** -- behaviour-preserving, detector silent, adversary still winning. Only the existential half of CONDITIONAL equivalence refuses these, and no prior repair system asserts it.
  * 2 changed observable behaviour on honest input, which the universal half catches.
