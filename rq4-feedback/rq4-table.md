
## RQ4 -- component ablations

Corpus fixed, pattern library fixed, patcher = `deterministic`, **31 contracts**. Each arm disables one mechanism and nothing else.

| arm | planned | attempts | verified | vs full | unsound | undecided | conflicts | disabled |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `full` | 28 | 55 | 22 | -- | -- | -- | -- | (nothing) |
| `no_feedback` | 28 | 55 | 22 | ±0 | -- | -- | -- | feedback |

`vs full` is the change in verified repairs against the complete system. `n/c` means **not comparable**: that arm checks less, so its `verified` column counts a weaker claim and the honest number is `unsound` instead -- patches it accepted that the full oracle **refutes**. `undecided` is held apart from that and never folded into it: those are patches the oracle could not judge, usually because no actor could exploit the original, and calling them refutations would let infrastructure failure inflate the finding.

* `no_feedback`: **measured, and it changed nothing** -- byte-identical to the full system across every contract, not merely equal in the `verified` column. 2 passes per arm with a graph attached, `FAILED_IN` and `Instance` wiped between arms.
  * The mechanism is live and connected. `failure_penalty` returns 1/(1+n), the penalty reaches the MWIS objective, and injecting a penalty of 0.02 flips **all 12** of the reentrancy class's conflicting rounds from `vuln.cei_reorder` to `gas.storage_to_memory_cache`. It is not disconnected -- that was a real defect, and it was fixed before this run.
  * **It is out of range.** A flip on this class needs a penalty of **0.0244 or lower**, which is **40 recorded failures** of one pattern in one structural context. Two passes over 31 contracts put the largest single edge at 18. The gap is one of scale rather than of wiring: a normalised gas score of ~122 against a severity-derived ~0.9 is a wide margin, and a 1/(1+n) discount closes it only very slowly. A steeper schedule, or a floor below which a pattern is dropped outright rather than discounted, would be the thing to change -- and that is a design question this run has now priced.
