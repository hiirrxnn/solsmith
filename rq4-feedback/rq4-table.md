
## RQ4 -- component ablations

Corpus fixed, pattern library fixed, patcher = `deterministic`, **31 contracts**. Each arm disables one mechanism and nothing else. Contextual blacklist at threshold 3, context key `first_active`.

| arm | planned | attempts | verified | vs full | unsound | undecided | conflicts | blacklisted | on trial | disabled |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `full` | 28 | 48 | 22 | -- | -- | -- | -- | 117 | 72 | (nothing) |
| `no_feedback` | 28 | 55 | 22 | ±0 | -- | -- | -- | -- | -- | feedback |

**What `full` excluded**, most often first:

* `vuln.access_control_modifier` — excluded 33x, handed back 17x
* `vuln.explicit_overflow_check` — excluded 29x, handed back 12x
* `vuln.nonreentrant_guard` — excluded 24x, handed back 8x
* `gas.short_circuit_ordering` — excluded 23x, handed back 14x
* `vuln.cei_reorder` — excluded 6x, handed back 2x
* `vuln.unguarded_initializer` — excluded 2x, handed back 6x

Of 72 trial admissions, **26 were the floor** — every candidate blacklisted, the least-discredited one let through — and 46 were the periodic trial. A high floor share means the cascade is still happening and is being caught rather than prevented.

`on trial` counts the other half of the same mechanism: pattern-rounds an open breaker withheld and then handed back, either on its periodic trial or because excluding it would have left the candidate set empty. The two columns only mean something together. The floor exists because the exclusion cascaded to nothing -- 22 verified repairs to 0 -- and that same floor is what could make the exclusion decorative, so an arm with `blacklisted` high and `on trial` equally high has not excluded anything; it has taken a round to arrive where it started.

`blacklisted` counts pattern-rounds the contextual blacklist excluded outright, as opposed to merely discounting. It is there so a null can be read: this arm returned a result identical to the full system twice, and neither artefact could say whether the mechanism had fired and changed nothing or had never fired at all. `--` on `no_feedback` is the mechanism correctly switched off; `--` on `full` means no pattern reached the threshold, which is a finding about the threshold rather than about feedback.


`vs full` is the change in verified repairs against the complete system. `n/c` means **not comparable**: that arm checks less, so its `verified` column counts a weaker claim and the honest number is `unsound` instead -- patches it accepted that the full oracle **refutes**. `undecided` is held apart from that and never folded into it: those are patches the oracle could not judge, usually because no actor could exploit the original, and calling them refutations would let infrastructure failure inflate the finding.

* `no_feedback`: **same verified count, different work.** The two arms agree on every contract's stage, round count and accepted count, so the mechanism costs nothing -- but they are not the same run: relative to `no_feedback`, the full system's rounds shift by equivalence: actor blind (undecided) +4; equivalence: benign divergence -2; equivalence: exploit not closed -9; patcher no-op +7. 2 passes per arm with a graph attached, `FAILED_IN` and `Instance` wiped between arms.
  * **The exclusion fired and cost nothing.** 117 pattern-rounds excluded outright and 72 handed back (26 by the floor, 46 on the periodic trial), for no change in verified repairs. Under a patcher that can attempt any pattern, that is the mechanism's honest price: it neither pays nor costs.
