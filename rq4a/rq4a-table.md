
## RQ4a -- does the LLM patcher earn its place?

31 contracts every arm finished.

`refuted` is a patch the oracle disproved -- benign divergence or an exploit left open. `undecided` is a round that concluded nothing, which is infrastructure or actor blindness and must not be read as either.

| arm | planned | patched | verified | rounds | no-op | refuted | undecided |
|---|---:|---:|---:|---:|---:|---:|---:|
| `llm` | 29 | 25 | **25** | 114 | 24 | 2 | 38 |
| `raw_llm` | 29 | 25 | **25** | 113 | 3 | 5 | 43 |
| `self_refine` | 29 | 25 | **25** | 113 | 2 | 7 | 45 |

**What it cost.** Tokens are the whole spend of the arm, including `self_refine`'s critique and revision calls.

| arm | prompt | completion | USD | tokens / verified | USD / verified |
|---|---:|---:|---:|---:|---:|
| `llm` | 314,230 | 117,481 | n/a | 17,268 | n/a |
| `raw_llm` | 198,138 | 159,729 | n/a | 14,315 | n/a |
| `self_refine` | 1,005,516 | 363,641 | n/a | 54,766 | n/a |

- `raw_llm` verifies **exactly as many** as the full system. Read the cost row before calling that a tie, and the rounds column before calling it a wash -- two arms can agree on outcomes and disagree entirely on what they spent reaching them.
- `self_refine` verifies **exactly as many** as the full system. Read the cost row before calling that a tie, and the rounds column before calling it a wash -- two arms can agree on outcomes and disagree entirely on what they spent reaching them.
