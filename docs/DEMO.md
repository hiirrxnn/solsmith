# Demo script

Fifteen minutes, three acts. Each act answers one question, and each ends on a
number rather than a claim.

## Before she arrives

**The demo needs no database, no Docker and no API key.** Verified end to end on
2026-09-18 with nothing but the repo and a Python venv: the browser demo calls
`optimise()` without a graph store, so the "Retrieved from the knowledge graph" panel is
served from the on-disk index `.kgindex/`, not from Neo4j. The patcher dropdown already
defaults to `deterministic (no API key)`.

Earlier versions of this script opened with a Docker dance — stop the native Neo4j, start
the container, check the code layer is not zero — on the belief that Act 1's retrieval
panel needed it. It does not, and that instruction was the single most fragile thing in
the demo. See the footnote if you want the graph up for questions.

```bash
.venv/bin/python -m solsmith.cli serve    # http://127.0.0.1:8000
```

**One pre-flight, and it is worth doing the night before, not the morning of.** Load
**Staking** and press **Optimise** once. It takes ~100 seconds and warms the Foundry
build cache, so the live run in front of her is the same length rather than a cold one.
You are looking for the PIPELINE panel to end on:

```
done — 2/3 rounds accepted, −88 runtime, +800 deploy, findings 4->3
```

If that line appears, every part of the demo works. If the page is blank, the tab loaded
before the server was ready — reload it.

Have a second terminal open at the repo root. Have `docs/EXPERIMENTS.md` open in an editor
for the follow-up questions.

> **Footnote — the graph.** Nothing in the three acts reads Neo4j, but `solsmith analyse
> --neo4j` and `solsmith retrieve --neo4j` do, so start it if you plan to show those. Two
> instances bind 7474/7687 and only the Docker one carries the 211k-node code layer:
> `/opt/homebrew/opt/neo4j/bin/neo4j stop`, then `open -a Docker`, then `docker start
> solsmith-neo4j` (~40s). `scripts/graph_report.py` must show six figures for `code-layer
> nodes`; `0` means you are on the native instance.

---

## Act 1 — "What does it do?"  (5 min, the browser)

Load **Staking** from the dropdown and press **Optimise**. Talk over the ~90s.

The contract is built so the two rewrites genuinely interfere: `claim()` is both a
storage-caching candidate *and* a CEI violation, and applying both naively breaks an
event. Say that before it finishes, so the result lands.

Point at, in order:

1. **PIPELINE** — it scaffolds a real Foundry project, measures a real gas baseline,
   runs Slither. Nothing is simulated.
2. **The plan, and the exclusions.** Every pattern it *didn't* apply is listed with the
   precondition that failed. This is the knowledge graph reasoning, visible.
3. **Retrieved from the knowledge graph** — real functions from real Etherscan
   contracts, with a trust score from how often that construction appears across the
   corpus.
4. **The verdict.** `claim()` accepts as CONDITIONAL with **exploit-closed** at
   `T2_FUZZ`; `shareOf()` accepts as STRICT at `T3_SYMBOLIC` for -88 gas.
5. **VERIFIED DIFF** — and the word *verified* is the point of act 2.

## Act 2 — "Why should I believe the fix is real?"  (5 min)

The argument, in order:

- Everyone else checks a repair by re-running a **scanner**. We tested that:
  five different fix strategies on one contract, **all five report Slither 1 -> 0
  findings**, and three of them ship a contract with a broken feature. A scanner
  cannot tell a working fix from a broken one.
- So we compare **behaviour** instead. Two obligations:
  - *forall benign inputs*, the two contracts agree — thousands of fuzzed inputs,
    same outputs, same balances, same events;
  - *exists an adversarial input* where they differ — an attacker contract that
    **actually robs the original and actually fails against the patch**.
- The second half is the contribution. Without it, deleting a function is a "fix":
  the scanner is happy, nothing is broken, and nothing has been proven.

Then the number that makes the case:

> Of 307 patches a real LLM produced, **77 changed observable behaviour for honest
> users** while still silencing the scanner. A scanner-based tool ships all seventy-seven.

## Act 3 — "Does it work at scale?"  (5 min, terminal)

```bash
.venv/bin/python -c "
import json; d=json.load(open('rq1-smartbugs-deterministic.json'))
print(json.dumps(d['summary']['funnel'], indent=2))"
```

143 real hacked contracts from SmartBugs. Report the funnel honestly -- the losses
before any patch is attempted are Slither's and the corpus's, not the tool's.

Headline: **every verified repair has its exploit demonstrated and then demonstrably
blocked.** No repair is claimed on a scanner's say-so.

If she asks what is *not* done, answer straight -- it is the strongest thing you can
say:

- `front_running` and `denial_of_service` have **no repair pattern defined**. Declared
  scope, not a silent gap.
- The binding constraint is **getting the attacker to the bug**, not the patcher. When
  the actor cannot rob the original we record *undecided*, never *fixed*. Most recent
  work has been teaching it to get in, which took reentrancy from 19% to 71% verified
  and the actors' own reach to 78% across the five classes that have one — measured by
  comparing each contract against itself, where exactly one of two contradictory
  assertions must fail and which one is the measurement.
- The LLM arm needs a paid key to iterate; the free tier is ~one corpus run per day.

### The one number to show if there is time for exactly one

```bash
grep -A2 'shipped' rq4/rq4-table.md
```

`no_outer_loop` is the ablation that accepts on precisely what prior work accepts on: a
clean compile, the author's tests, no new Slither finding. On the 31-contract reentrancy
class it ships **13 patches the full oracle refutes** -- and **10 of those are vacuous**:
behaviour-preserving, detector silent, adversary still draining the contract.

That is the thesis in one row. Everything except running the attack passes those ten, so
only the existential half of the obligation refuses them, and no prior repair system
asserts it. The other three changed what honest users see, which the universal half
catches.

If she pushes on the other six arms, the honest answer is that three are null and two of
those nulls are *structural* -- `no_code_rag` removes an input the rule library never
reads, `no_symbolic` removes a proof tier that cannot fire on legacy code with external
calls. The table says so rather than scoring them zero, which is the more defensible
posture and the one to lead with.

---

## If something breaks

| symptom | cause | fix |
|---|---|---|
| the page is blank | the tab loaded before uvicorn was listening | reload it; `curl -s -o /dev/null -w '%{http_code}' 127.0.0.1:8000` should say 200 |
| Optimise takes far longer than ~100s | something else is using the CPU — a corpus run in another terminal | `pkill -f run_corpus` and re-run; a background arm makes the live demo two to three times slower |
| LLM patcher errors | free-tier quota spent, and it resets at **Pacific** midnight, not local | leave the dropdown on `deterministic`; it needs no key and produces the same verified result on `Staking` and `Vault` |
| `ServiceUnavailable` from a `--neo4j` CLI command | no graph running — the three acts never need one | see the graph footnote above |
| `graph_report.py` says `code-layer nodes 0` | you are on the native instance, which has only the pattern layer | stop it, start the container; rebuilding natively takes hours |
| a shell script dies on an arm64 wheel | Intel Homebrew bash under Rosetta | scripts re-exec themselves; see `scripts/e2e.sh` |

**Fall back to `--patcher deterministic` for the live demo.** It needs no API key, no
network, and produces the same verified result on `Staking` and `Vault`. Show the LLM
only if quota is confirmed available that morning.

## One-liner if she asks for the thesis in a sentence

> An LLM optimises gas and repairs vulnerabilities using a knowledge graph of 97,000
> real functions, and every change is kept only if honest users cannot tell the
> difference *and* an attacker who could rob the original no longer can.
