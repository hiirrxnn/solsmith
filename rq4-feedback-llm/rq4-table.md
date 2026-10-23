
## RQ4 -- component ablations

Corpus fixed, pattern library fixed, patcher = `llm`, **31 contracts**. Each arm disables one mechanism and nothing else. Contextual blacklist at threshold 3, context key `first_active`.

| arm | planned | attempts | verified | vs full | unsound | undecided | conflicts | blacklisted | on trial | disabled |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `full` | 29 | 77 | 25 | -- | -- | -- | -- | 95 | 57 | (nothing) |
| `no_feedback` | 29 | 92 | 25 | ±0 | -- | -- | -- | -- | -- | feedback |

**What `full` excluded**, most often first:

* `vuln.nonreentrant_guard` — excluded 42x, handed back 15x
* `vuln.explicit_overflow_check` — excluded 35x, handed back 12x
* `gas.short_circuit_ordering` — excluded 12x, handed back 27x
* `vuln.cei_reorder` — excluded 3x, handed back 1x
* `vuln.replace_weak_randomness` — excluded 3x, handed back 1x

Of 57 trial admissions, **19 were the floor** — every candidate blacklisted, the least-discredited one let through — and 38 were the periodic trial. A high floor share means the cascade is still happening and is being caught rather than prevented.

`on trial` counts the other half of the same mechanism: pattern-rounds an open breaker withheld and then handed back, either on its periodic trial or because excluding it would have left the candidate set empty. The two columns only mean something together. The floor exists because the exclusion cascaded to nothing -- 22 verified repairs to 0 -- and that same floor is what could make the exclusion decorative, so an arm with `blacklisted` high and `on trial` equally high has not excluded anything; it has taken a round to arrive where it started.

`blacklisted` counts pattern-rounds the contextual blacklist excluded outright, as opposed to merely discounting. It is there so a null can be read: this arm returned a result identical to the full system twice, and neither artefact could say whether the mechanism had fired and changed nothing or had never fired at all. `--` on `no_feedback` is the mechanism correctly switched off; `--` on `full` means no pattern reached the threshold, which is a finding about the threshold rather than about feedback.


`vs full` is the change in verified repairs against the complete system. `n/c` means **not comparable**: that arm checks less, so its `verified` column counts a weaker claim and the honest number is `unsound` instead -- patches it accepted that the full oracle **refutes**. `undecided` is held apart from that and never folded into it: those are patches the oracle could not judge, usually because no actor could exploit the original, and calling them refutations would let infrastructure failure inflate the finding.

* `no_feedback`: **same verified count, different work.** The two arms agree on every contract's stage, round count and accepted count, so the mechanism costs nothing -- but they are not the same run: relative to `no_feedback`, the full system's rounds shift by compile -1; equivalence: actor blind (undecided) -18; equivalence: exploit not closed -1; equivalence: inconclusive +1; no gas win +2; patcher no-op +15. 2 passes per arm with a graph attached, `FAILED_IN` and `Instance` wiped between arms.
  * **The exclusion fired and cost nothing.** 95 pattern-rounds excluded outright and 57 handed back (19 by the floor, 38 on the periodic trial), for no change in verified repairs. Under a patcher that can attempt any pattern, that is the mechanism's honest price: it neither pays nor costs.
