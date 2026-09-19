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

**One pre-flight, and it is worth doing the night before, not the morning of.** Set the
patcher to **LLM**, load **Vault**, press **Optimise** once. It warms the Foundry build
cache so the live run is the same length rather than a cold one, and it confirms the key
has quota. You are looking for two things:

```
knowledge graph connected — 211,893 code-layer nodes of 211,941     <- first line
done — 2/4 rounds accepted, ... findings 5->3                       <- last line
```

If both appear, every part of the demo works. If the first line says *no knowledge graph
reachable*, the container is down — see the footnote. If the page is blank, the tab loaded
before the server was ready; reload it. If the browser shows an old layout, hard-reload —
it caches `index.html` and that is how the graph line came to be missing once.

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

Set the patcher to **LLM**, load **Vault**, press **Optimise**. ~2.5 minutes; talk over it.

Measured over five runs at temperature 0, the *verdicts* are stable and the *gas number is
not* — say the shape out loud, never a specific saving:

| | |
|---|---|
| `Vault.withdraw()` | **ACCEPTED**, CONDITIONAL, `T2_FUZZ`, exploit closed |
| `Vault.ratio(uint256)` | **ACCEPTED**, STRICT, `T3_SYMBOLIC` |
| `Vault.deposit()` | rejected — no actor could rob the original, so *undecided*, never *fixed* |
| `Vault <contract scope>` | rejected — `benign_equiv=False`, the model changed honest behaviour |
| summary | `2/4 rounds accepted, findings 5->3` |

Runtime gas came back −5731 twice and −188 once, because the model picks a different
caching strategy each time. Quote "it found a real saving", not a figure.

Point at, in order:

1. **knowledge graph connected — 211,893 code-layer nodes.** First line in the panel. The
   retrieval below is served from Neo4j, not from a local file.
2. **PIPELINE** — a real Foundry project, a real gas baseline, real Slither findings.
   Nothing is simulated.
3. **The plan, and the exclusions.** Every pattern it did *not* apply, with the
   precondition that failed. This is the graph reasoning, visible.
4. **Retrieved from the knowledge graph** — real functions from real Etherscan contracts,
   with a trust score from how often that construction appears across the corpus.
5. **`withdraw()` accepted with exploit closed**, and **`ratio()` accepted at the symbolic
   tier**. Those two are the thesis's two objectives, met on one contract in one run.
6. **The contract-scope rejection.** This is the one to linger on: the model wrote a patch
   that compiles and satisfies Slither, and the oracle refused it because honest users
   would have seen a difference. A scanner-based tool ships that patch. Act 2 is why.

**If you have two minutes spare, run Staking on LLM afterwards.** It rejects `claim()` for
the same reason — `benign_equiv=False`, five runs out of five — and lands on
`1/3 accepted, findings 4->4`. Two different contracts, same refusal, is a stronger claim
than one. Do not lead with it: on its own it looks like a tool that repaired nothing.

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

**Fall back to `deterministic` only if the key dies mid-demo.** It needs no API key and
no network. Be aware it tells a *different* story on the same contracts: the rule library
writes a correct CEI reorder, so `Staking.claim()` is accepted with the exploit closed and
the summary reads `2/3 accepted, findings 4->3`. That is a better funnel and a weaker
argument — nothing gets refused, so the oracle never visibly does its job. Use it to keep
the demo alive, not as the version you would rather show.

## One-liner if she asks for the thesis in a sentence

> An LLM optimises gas and repairs vulnerabilities using a knowledge graph of 97,000
> real functions, and every change is kept only if honest users cannot tell the
> difference *and* an attacker who could rob the original no longer can.
