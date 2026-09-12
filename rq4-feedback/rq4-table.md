
## RQ4 -- component ablations

Corpus fixed, pattern library fixed, patcher = `deterministic`, **31 contracts**. Each arm disables one mechanism and nothing else.

| arm | planned | attempts | verified | vs full | unsound | undecided | conflicts | blacklisted | disabled |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `full` | 2 | 1 | 0 | -- | -- | -- | -- | 7 | (nothing) |
| `no_feedback` | 28 | 55 | 22 | +22 | -- | -- | -- | -- | feedback |
`blacklisted` counts pattern-rounds the contextual blacklist excluded outright, as opposed to merely discounting. It is there so a null can be read: this arm returned a result identical to the full system twice, and neither artefact could say whether the mechanism had fired and changed nothing or had never fired at all. `--` on `no_feedback` is the mechanism correctly switched off; `--` on `full` means no pattern reached the threshold, which is a finding about the threshold rather than about feedback.


`vs full` is the change in verified repairs against the complete system. `n/c` means **not comparable**: that arm checks less, so its `verified` column counts a weaker claim and the honest number is `unsound` instead -- patches it accepted that the full oracle **refutes**. `undecided` is held apart from that and never folded into it: those are patches the oracle could not judge, usually because no actor could exploit the original, and calling them refutations would let infrastructure failure inflate the finding.

* `no_feedback`: **+22 verified** against the full system, over 2 passes with a graph attached.
