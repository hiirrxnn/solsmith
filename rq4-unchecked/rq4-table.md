
## RQ4 -- component ablations

Corpus fixed, pattern library fixed, patcher = `deterministic`, **51 contracts**. Each arm disables one mechanism and nothing else.

| arm | planned | attempts | verified | vs full | unsound | undecided | conflicts | disabled |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `full` | 46 | 92 | 28 | -- | -- | -- | -- | (nothing) |
| `no_outer_loop` | 46 | 92 | 46 | n/c | 29 | 28 | -- | outer_loop |

`vs full` is the change in verified repairs against the complete system. `n/c` means **not comparable**: that arm checks less, so its `verified` column counts a weaker claim and the honest number is `unsound` instead -- patches it accepted that the full oracle **refutes**. `undecided` is held apart from that and never folded into it: those are patches the oracle could not judge, usually because no actor could exploit the original, and calling them refutations would let infrastructure failure inflate the finding.


**1 contract(s) excluded from every column**, because a per-contract wall-clock timeout is machine load rather than an ablation effect, and a contract that finished in one arm and was killed in the next would move that arm's funnel for a reason that has nothing to do with the mechanism under test:

* `0xf2570186500a46986f3139f65afedc2afe4f445d.sol` -- timeout: exceeded 1800s in `full`

* `no_outer_loop`: shipped **29 patches the oracle refutes**. Every one compiles, passes the author's tests and satisfies Slither. A further 28 it accepted are undecided rather than wrong.
  * (the two arms diverged beyond the acceptance gate, so the refutations cannot be split from these artefacts)
