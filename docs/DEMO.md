# Demo script

Fifteen minutes, three acts. Each act answers one question, and each ends on a
number rather than a claim.

## Before she arrives

**Start the container, not the native install.** There are two Neo4j
instances on this machine and only one of them has the code layer:

| | database | holds |
|---|---|---|
| `solsmith-neo4j` (Docker, `./.neo4j/data`) | 279 MB | pattern layer **and** the 211,937-node code graph |
| Homebrew, `/opt/homebrew/var/neo4j` | 1.8 MB | pattern layer only |

They bind the same ports (7474, 7687), so exactly one can run. Verified
2026-09-14: the native one was up, `graph_report.py` printed `code-layer nodes
0`, and Act 1's "Retrieved from the knowledge graph" panel has nothing to show
in that state. Rebuilding the code layer natively is `solsmith index --corpus
<dir> --neo4j`, which takes hours -- not a demo-morning operation.

```bash
/opt/homebrew/opt/neo4j/bin/neo4j stop    # free 7474/7687 if it is running
open -a Docker                            # then wait for the whale to settle
docker start solsmith-neo4j               # ~40s to accept connections
```

```bash
.venv/bin/python -m solsmith.cli serve    # http://127.0.0.1:8000
```

**Check the code layer is there before she arrives.** This is the one
pre-flight check that matters, because the pipeline runs perfectly well
against a graph with no code layer -- it just retrieves nothing, silently:

```bash
.venv/bin/python scripts/graph_report.py | tail -20
```

`code-layer nodes` must read six figures, not `0`. If it reads 0 you are
pointed at the wrong instance.

Have a second terminal open at the repo root. Have `docs/EXPERIMENTS.md` open in
an editor for the follow-up questions.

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

> Of 201 patches a real LLM produced, **66 changed observable behaviour for honest
> users** while still silencing the scanner. A scanner-based tool ships all sixty-six.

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
| graph stages fail, or `ServiceUnavailable` | Docker Desktop not running | `open -a Docker`, wait, then `docker start solsmith-neo4j` |
| ...and the container will not bind its ports | the native Neo4j has them | `/opt/homebrew/opt/neo4j/bin/neo4j stop`, then `docker start solsmith-neo4j` |
| graph stages run but `function_context` is empty, or `graph_report.py` says `code-layer nodes 0` | you are on the native instance, which has only the pattern layer | stop it and start the container; rebuilding natively is `solsmith index --corpus <dir> --neo4j`, hours |
| LLM patcher errors | free-tier quota spent | demo with `--patcher deterministic` |
| a shell script dies on an arm64 wheel | Intel Homebrew bash under Rosetta | scripts re-exec themselves; see `scripts/e2e.sh` |

**Fall back to `--patcher deterministic` for the live demo.** It needs no API key, no
network, and produces the same verified result on `Staking` and `Vault`. Show the LLM
only if quota is confirmed available that morning.

## One-liner if she asks for the thesis in a sentence

> An LLM optimises gas and repairs vulnerabilities using a knowledge graph of 97,000
> real functions, and every change is kept only if honest users cannot tell the
> difference *and* an attacker who could rob the original no longer can.
