
## RQ4a -- does the LLM patcher earn its place?

31 contracts every arm finished.

`refuted` is a patch the oracle disproved -- benign divergence or an exploit left open. `undecided` is a round that concluded nothing, which is infrastructure or actor blindness and must not be read as either.

| arm | planned | patched | verified | rounds | no-op | refuted | undecided |
|---|---:|---:|---:|---:|---:|---:|---:|
| `llm` | 28 | 23 | **23** | 98 | 13 | 31 | 4 |
| `raw_llm` | 28 | 23 | **23** | 98 | 2 | 34 | 21 |
| `self_refine` | 26 | 22 | **22** | 92 | 5 | 27 | 15 |

**What it cost.** Tokens are the whole spend of the arm, including `self_refine`'s critique and revision calls.

| arm | prompt | completion | USD | tokens / verified | USD / verified |
|---|---:|---:|---:|---:|---:|
| `llm` | 144,418 | 58,546 | n/a | 8,825 | n/a |
| `raw_llm` | 55,023 | 45,882 | n/a | 4,387 | n/a |
| `self_refine` | 194,320 | 66,550 | n/a | 11,858 | n/a |

- `raw_llm` verifies **exactly as many** as the full system. Read the cost row before calling that a tie, and the rounds column before calling it a wash -- two arms can agree on outcomes and disagree entirely on what they spent reaching them.
- The full system verifies **1 more** than `self_refine` on the same 31 contracts.
