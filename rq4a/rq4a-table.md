
## RQ4a -- does the LLM patcher earn its place?

31 contracts every arm finished.

`refuted` is a patch the oracle disproved -- benign divergence or an exploit left open. `undecided` is a round that concluded nothing, which is infrastructure or actor blindness and must not be read as either.

| arm | planned | patched | verified | rounds | no-op | refuted | undecided |
|---|---:|---:|---:|---:|---:|---:|---:|
| `llm` | 29 | 25 | **25** | 112 | 21 | 3 | 39 |
| `raw_llm` | 29 | 25 | **25** | 112 | 2 | 5 | 45 |
| `self_refine` | 29 | 25 | **25** | 112 | 5 | 5 | 47 |

**What it cost.** Tokens are the whole spend of the arm, including `self_refine`'s critique and revision calls.

| arm | prompt | completion | USD | tokens / verified | USD / verified |
|---|---:|---:|---:|---:|---:|
| `llm` | 301,543 | 102,229 | n/a | 16,151 | n/a |
| `raw_llm` | 197,543 | 156,435 | n/a | 14,159 | n/a |
| `self_refine` | 970,717 | 338,376 | n/a | 52,364 | n/a |

- `raw_llm` verifies **exactly as many** as the full system. Read the cost row before calling that a tie, and the rounds column before calling it a wash -- two arms can agree on outcomes and disagree entirely on what they spent reaching them.
- `self_refine` verifies **exactly as many** as the full system. Read the cost row before calling that a tie, and the rounds column before calling it a wash -- two arms can agree on outcomes and disagree entirely on what they spent reaching them.
