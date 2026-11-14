
## RQ4a -- does the LLM patcher earn its place?

31 contracts every arm finished.

`refuted` is a patch the oracle disproved -- a benign divergence, an honest caller locked out, or an exploit left open. `undecided` is a round that concluded nothing, which is infrastructure or actor blindness and must not be read as either.

| arm | planned | patched | verified | rounds | no-op | refuted | undecided |
|---|---:|---:|---:|---:|---:|---:|---:|
| `llm` | 29 | 28 | **28** | 114 | 29 | 4 | 34 |
| `raw_llm` | 29 | 27 | **27** | 113 | 2 | 11 | 48 |
| `self_refine` | 29 | 27 | **27** | 114 | 2 | 17 | 48 |

**What it cost.** Tokens are the whole spend of the arm, including `self_refine`'s critique and revision calls.

| arm | prompt | completion | USD | tokens / verified | USD / verified |
|---|---:|---:|---:|---:|---:|
| `llm` | 316,269 | 108,267 | n/a | 15,162 | n/a |
| `raw_llm` | 198,133 | 161,566 | n/a | 13,322 | n/a |
| `self_refine` | 909,169 | 300,711 | n/a | 44,810 | n/a |

- The full system verifies **1 more** than `raw_llm` on the same 31 contracts.
- The full system verifies **1 more** than `self_refine` on the same 31 contracts.
