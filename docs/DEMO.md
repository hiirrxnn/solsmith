# Demo script

Eighteen minutes, four acts. Each answers one question and ends on a number rather than a
claim. Act 0 is the one to drop if you are running short — Act 1 demonstrates the graph
working, so the others still stand without it.

| | question | where | mins |
|---|---|---|---|
| Act 0 | "you built a knowledge graph — show me" | terminal + Neo4j Browser | 3 |
| Act 1 | "what does it do?" | browser, LLM + Vault | 5 |
| Act 2 | "why should I believe the fix is real?" | talking | 5 |
| Act 3 | "does it work at scale?" | terminal | 5 |

## Before she arrives

**One command, from a cold machine or a warm one:**

```bash
bash scripts/demo_up.sh
```

It starts Neo4j if it is not running, starts the web server in the background if nothing
is serving, then runs the pre-flight. On a machine that is already up it only runs the
pre-flight, so it is safe to run twice. Neo4j is **not** a login service: a reboot stops
it and the server both, and one did, the night before the first demo, an hour after
everything had passed. Then open <http://127.0.0.1:8000>.

The pre-flight is fourteen checks — the graph and its code layer, the Neo4j browser, the
server, the front end being uncacheable, LLM quota (three probes, because the free tier's
cap is enforced loosely), the backup dump, every Act 0 and Act 3 command, and the
machine's load. It prints the failing command's own output, so a red line tells you what
to do rather than only that something is wrong. On its own: `bash scripts/demo_preflight.sh`.

**The demo runs on the real graph and the real model.** The panel's first line names the
graph it connected to, and the patcher dropdown has to be switched to **LLM** — it defaults
to `deterministic (no API key)`. Both degrade rather than fail: with Neo4j down, Act 1
retrieves from the on-disk index `.kgindex/` and says so in that first line; with the key
dead, the deterministic patcher needs nothing (see *If something breaks*).

New terminals need no setup. The package puts `.venv/bin` on `PATH` itself, which is what
Slither needs to find `solc`, so `.venv/bin/python -m solsmith.cli ...` works in a fresh
shell.

**One warm-up run, well before she arrives** — done the night before the first demo, and
worth repeating once the morning of if the machine restarted. Set the patcher to **LLM**,
load **Vault**, press **Optimise** once. It warms the Foundry build
cache so the live run is the same length rather than a cold one, and it confirms the key
has quota. You are looking for two things:

```
knowledge graph connected — 211,893 code-layer nodes of 211,970     <- first line
  (the code layer is fixed; the total grows by a few nodes as runs add evidence)
done — 2/4 rounds accepted, ... findings 5->3                       <- last line
```

If both appear, every part of the demo works. If the first line says *no knowledge graph
reachable*, Neo4j is down — `bash scripts/demo_up.sh`. If the page is blank, the tab loaded
before the server was ready; reload it. If the browser shows an old layout, hard-reload —
it caches `index.html` and that is how the graph line came to be missing once.

Have a second terminal open at the repo root. Have `docs/EXPERIMENTS.md` open in an editor
for the follow-up questions.

> **Footnote — the graph.** It runs natively, and does **not** start with the machine:
> `scripts/demo_up.sh` starts it, or by hand `/opt/homebrew/opt/neo4j/bin/neo4j start`
> (~35s to accept connections), browser at
> <http://localhost:7474>, user `neo4j`, password from `.env`. It holds the full
> 211,893-node code layer.
>
> It used to live in Docker. Docker Desktop's VM burned roughly **three cores at idle** to
> serve a container using 2.4%, which is most of why one Act 1 run took 585 seconds; its
> daemon also wedged for thirty minutes after a stop/start under that load. The database
> was dumped and loaded into the native instance on 2026-09-20 — same 211,957 nodes,
> 428,968 edges — and Act 1 went from 77s to **59s**. Docker is no longer used or needed.
> The container and its volume are still there if you ever want them back.

---

## Act 0 — "You built a knowledge graph. Show me."  (3 min, terminal + browser)

Act 1 shows what the graph *does*. This shows that it exists. Skip it only if you are
short on time — it is the segment that answers "is this a real graph or a lookup table".

**1. The scale, in one command.**

```bash
.venv/bin/python scripts/graph_report.py
```

> 211,893 code-layer nodes — 97,013 functions, 81,506 state variables, 21,562 contracts,
> 11,812 modifiers — and 428,904 edges across DECLARES, READS, WRITES, CALLS, GUARDED_BY,
> INHERITS, OWNS. Built by static analysis over Etherscan and SmartBugs, not hand-written.

**2. A guided tour, no login required.**

```bash
.venv/bin/python scripts/graph_tour.py
```

Five sections, each printing the Cypher that produced it before the rows, so she can see
the query and the answer together:

- **scale** — every label and relationship type with its count, read live
- **the reasoning layer** — `CONFLICTS_WITH`, `ENABLES`, `MAY_VIOLATE` laid out; this is
  the input to the planner's maximum-weight independent set
- **the code layer** — `EtheramaCore`, a real Etherscan contract, with
  `getUserReward` making **9 external calls and carrying no guard**. That is the shape the
  whole system exists to find, in a contract nobody curated
- **where a precondition comes from** — `unprotected_state_mutation` shown as the Cypher
  that computes it, against 29,539 `GUARDED_BY` edges. Not a guess, a query
- **what the graph has learned** — `EVIDENCE_FOR` instances from this system's own
  verified runs, with mean measured gas per pattern

Prefer this to the browser when she is watching. It needs no password, cannot fail to
connect mid-sentence, and shows the query rather than just the picture.

**3. The graph itself, in Neo4j Browser** — <http://localhost:7474>, optional, and worth
it for one screen. **Log in before she arrives** (user `neo4j`, password from `.env`);
fumbling a login live is the one avoidable stumble here. Then:

*The reasoning layer — paste this first:*

```cypher
MATCH p=(:Pattern)-[]->() RETURN p
```

Eighteen patterns and 48 edges. Point at one edge in particular:

> `vuln.cei_reorder` —CONFLICTS_WITH→ `gas.storage_to_memory_cache`

That is the whole thesis in one relationship. The security repair wants to move the
external call *after* the state writes; the gas rewrite wants to hoist a repeated read
*before* it. Applying both naively breaks the contract, and the planner resolves it as a
maximum-weight independent set over exactly these edges. Also visible: `ENABLES`
(`access_control_modifier` → `bitmap_role_packing`), `ESTABLISHES`, `MAY_VIOLATE`.

*Only the reasoning edges, if the full picture is too busy:*

```cypher
MATCH p=(:Pattern)-[:CONFLICTS_WITH|ENABLES|MAY_VIOLATE|SUBSUMES]->() RETURN p
```

Twelve edges; the `cei_reorder` ↔ `storage_to_memory_cache` conflict is easy to find.

*The code layer — then this:*

```cypher
MATCH p=(c:Contract {name:'EtherBank'})-[:DECLARES]->(f:Function)-[:READS|WRITES]->(v:StateVar) RETURN p
```

A real hacked contract from SmartBugs, small enough to read: three functions and the one
balance they all touch. `withdrawBalance` reads *and* writes `userBalances` and makes an
external call -- the reentrancy shape, as a picture. The attacker in the demo robs this
contract.

Not `CLRSToken ... LIMIT 40`, which this script used to suggest: it has 12 functions and
83 state variables, and the limit is spent on storage before any function appears. And not
`MATCH (n:Function) RETURN n`: it returns nodes without their relationships, so it draws
unconnected dots.

*If she asks "how do you know a function is guarded?":*

```cypher
MATCH p=(f:Function)-[:GUARDED_BY]->(:Modifier) WHERE f.n_external_calls > 0 RETURN p LIMIT 25
```

29,539 `GUARDED_BY` edges. This is where `unprotected_state_mutation` comes from — the
preconditions are read off the graph, not guessed.

**4. The optimisation is a real objective, not a rule list.**

```bash
.venv/bin/python -m solsmith.cli frontier fixtures/Vault.sol --steps 5
```

Watch `Vault.withdraw()` as α moves from 0 to 1: at α=1.0 the plan **drops**
`access_control_modifier` and keeps only `cei_reorder`. The planner is trading security
against gas under one objective function, and you can see the plan change. GasAgent has no
security term and SCPatcher has no gas term, so neither can produce that row.

**5. Retrieval is graph-weighted, not nearest-neighbour.**

```bash
.venv/bin/python -m solsmith.cli retrieve fixtures/Vault.sol --index .kgindex --neo4j
```

Look at the `d=… → …` column on `Vault.ratio()`: `SafeMath.mul` moves from 1.004 to
**0.148** because the graph has seen that construction 890 times. Vector similarity
proposes; graph frequency decides.

---

## Act 1 — "What does it do?"  (5 min, the browser)

Set the patcher to **LLM**, load **Vault**, press **Optimise**. **About a minute** on a
quiet machine with the cache warm — 61s measured 2026-09-21, 59s the day before. The
"~2.5 minutes" this line used to claim came from a run competing with a corpus sweep;
see the load row in the recovery table if it runs long.

Measured over five runs at temperature 0, the *verdicts* are stable and the *gas number is
not* — say the shape out loud, never a specific saving:

| | |
|---|---|
| `Vault.withdraw()` | **ACCEPTED**, CONDITIONAL, `T2_FUZZ`, exploit closed |
| `Vault.ratio(uint256)` | **ACCEPTED**, STRICT, `T3_SYMBOLIC` |
| `Vault.deposit()` | rejected — no actor could rob the original, so *undecided*, never *fixed* |
| `Vault <contract scope>` | rejected — `benign_equiv=False`, the model changed honest behaviour |
| summary | `2/4 rounds accepted, findings 5->3` |

Runtime gas used to come back either −5731 or −188, and the reason was not a caching
strategy. The −5731 runs were the ones where the model also locked `withdraw()` to the
deployer (see point 5 below): the gas probe calls as an ordinary user and counted a
reverted call's gas, so a `withdraw()` refused on its first line looked ~5,500 gas
"cheaper". Both halves of that are closed: the lock-out probe refuses the patch
(075c3de, 2026-10-04), and a function the patch refuses an ordinary user is left out of
the saving and listed as `refused` (20f313f, 2026-10-12). The real, proven saving is
`ratio()`'s **−188** (STRICT, symbolic tier), present in every run. If asked about gas,
point at `ratio()`.

Last verified 2026-09-27 on the final pipeline: 64s, all four verdicts as above; again
2026-09-28 twice -- 71s with the lock-out (−5731), ~80s with a clean reorder (−188),
same four verdicts both times. One further run that morning hung for over three minutes
on a single model call; see the recovery table.

**Not yet re-rehearsed since the lock-out probe landed.** Each Act 1 run spends model
quota, and the October campaigns needed all of it. On a run where the model adds the
deployer check, expect `withdraw()` **rejected — honest caller locked out** where the
table says accepted, and possibly a different summary line; on a clean reorder, the table
as it stands. The refusal was checked on forge when the probe landed, not through the web
panel. Run Act 1 twice before the next demo and rewrite this table from what it prints.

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

   **Read the diff before she does.** On some runs the model's `withdraw()` patch reorders
   the call *and* adds `require(msg.sender == factory, ...)` (on others it is a clean
   reorder -- check which you got) -- only the deployer can withdraw, so ordinary
   depositors are locked out. Until 2026-10-04 the oracle accepted that. It now refuses
   it, and if your run got that patch, it is worth more than the clean one:

   > *"The model also restricted withdraw to the deployer. That closes the exploit -- the
   > attacker can't withdraw either -- so the attack half alone would accept it. The
   > honest-user half refuses it: one ordinary call to every entrypoint, as an ordinary
   > user, and if the original served it the patch must too. We found this gap rehearsing
   > the first demo; Act 2 has how many of the model's patches it now refuses."*

   Code at `verify/harness_gen.py` (`render_lockout_tests`). The one exception is read off
   the original's behaviour, never off the plan: a call that destroyed or emptied the
   contract, paid the caller more than it put in, or wrote the caller into a role slot
   *was* the vulnerability, and refusing it is the repair. What the probe still allows is
   a guard that serves the small call it makes and refuses a large one: that is what a
   guard does, and the conditional relation permits it by design.
6. **The contract-scope rejection.** This is the one to linger on: the model wrote a patch
   that compiles and satisfies Slither, and the oracle refused it because honest users
   would have seen a difference. A scanner-based tool ships that patch. Act 2 is why.

**If you have two minutes spare, run Staking on LLM afterwards.** It rejects `claim()` for
the same reason — `benign_equiv=False`, five runs out of five — and lands on
`1/3 accepted, findings 4->4`. Two different contracts, same refusal, is a stronger claim
than one. Do not lead with it: on its own it looks like a tool that repaired nothing.
Re-verified 2026-09-27 on the final pipeline: 56s, same verdicts.

## Act 2 — "Why should I believe the fix is real?"  (5 min)

The argument, in order:

- Everyone else checks a repair by re-running a **scanner**. We tested that:
  five different fix strategies on one contract, **all five report Slither 1 -> 0
  findings**, and three of them ship a contract with a broken feature. A scanner
  cannot tell a working fix from a broken one.
- So we compare **behaviour** instead. Two obligations:
  - *forall benign inputs*, the patch never accepts anything the original would
    refuse, and wherever both accept they agree — same outputs, same balances, same
    events, over thousands of fuzzed inputs. It may refuse more, because that is what a
    guard does -- but not an ordinary user's ordinary call that the original served,
    which is the `withdraw()` lock-out;
  - *exists an adversarial input* where they differ — an attacker contract that
    **actually robs the original and actually fails against the patch**.
- The second half is the contribution. Without it, a patch that silences the scanner
  and leaves the hole open is a "fix": nothing honest users see changes, every check
  passes, and the attacker still drains the contract. Across the corpus, 50 of the rule
  library's 74 refutable patches are exactly that.

Then the number that makes the case:

> Of 541 patches a real LLM produced, **24 changed observable behaviour for honest
> users** and 8 more locked them out, while still silencing the scanner. A scanner-based
> tool ships all thirty-two.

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

- Three kinds of bug are **declared out of scope**, not silently missed
  (`docs/BUILD_ORDER.md` §13). *Gas-limit denial of service* (four contracts): reaching
  the vulnerable state takes more gas than one test transaction holds. *Front-running*:
  the fixes are commit-reveal, two transactions by nature. *Weak randomness proper*: it
  needs entropy the attacker does not control, which no local rewrite provides. The first
  two are the same missing piece -- an attack that spans several transactions -- and that
  is the next thing being built. The two classes that had no pattern at all before late
  October now have one each, `pull_over_push` (denial of service, `DosAuction`) and
  `blockhash_window` (bad randomness), and each repairs a contract the library could not.
- **A repair may refuse more than the original, within limits.** Under conditional
  equivalence a guard is allowed to refuse inputs the original accepted; since 2026-10-04
  it may not refuse an ordinary user's ordinary call that the original served (Act 1's
  `withdraw()`). A guard that serves small calls and refuses large ones still passes, by
  design.
- The binding constraint is **getting the attacker to the bug**, not the patcher. When
  the actor cannot rob the original we record *undecided*, never *fixed*. Much of
  October's work went into teaching it to get in, which took reentrancy from 19% to 77%
  repaired and the actors' own reach to 72% across the five classes that measurement
  covers — measured by comparing each contract against itself, where exactly one of two
  contradictory assertions must fail and which one is the measurement.
- The LLM arm needs a paid key to iterate: the free tier's 500 requests a day cover about
  half of one corpus arm, so each LLM measurement takes two days.

### The one number to show if there is time for exactly one

```bash
grep -A2 'shipped' rq4-unchecked/rq4-table.md
```

`no_outer_loop` is the ablation that accepts on precisely what prior work accepts on: a
clean compile, the author's tests, no new Slither finding. On the 52-contract
unchecked-call class it ships **38 patches the full oracle refutes** -- every one
compiles, passes the tests and satisfies Slither. (On the reentrancy class, which the
other ablations use, it ships 2: the rule library now gets little wrong there.)

For *which way* they fail, go to the whole corpus rather than this table (once the arm
accepts a bad patch its later rounds start from different code, so they cannot be matched
round for round with the full system's):

> Across all 143 contracts a detector-only verifier would ship 314 of the rule library's
> patches. **74 are refutable, and 50 of those are vacuous** -- behaviour-preserving,
> detector silent, the attacker still draining the contract.

That is the thesis in one number. Everything except running the attack passes those 50,
so only the existential half of the obligation refuses them, and no prior repair system
asserts it. Of the other 24, 15 changed what honest users see, which the universal half
catches, and 9 locked an honest caller out, which needs the ordinary-user probe.

If she pushes on the other six arms, the honest answer is that three are null and two of
those nulls are *structural* -- `no_code_rag` removes an input the rule library never
reads, `no_symbolic` removes a proof tier that cannot fire on legacy code with external
calls. The table says so rather than scoring them zero, which is the more defensible
posture and the one to lead with.

---

## One thing deliberately left undone

`scripts/e2e.sh` reports `priors: mirror in sync` as **failed**, and that is correct rather
than broken. The graph has learned from its own verified runs and now holds more evidence
than the portable `.ess-priors.json` — `gas.storage_to_memory_cache` at 12 measured
instances against the file's 9, and `cei_reorder` and `access_control_modifier` behind by
two each (`python scripts/sync_priors.py --check`, 2026-10-28). That is drift through
ordinary use, which is exactly what the check is for. The file was last synced on
2026-09-21, from 3 instances to 9, and the graph has kept learning since.

It is not synced on purpose. `.ess-priors.json` feeds pattern ranking, so changing it is
changing a measurement input, and every committed artefact and the Vault run were
measured against the current values. Sync it only as the first step of a re-measurement,
with `python scripts/sync_priors.py`, never between a campaign and its write-up.

`scripts/demo_preflight.sh` does not check this, so the demo pre-flight stays clean.

## If something breaks

**Check the machine is idle before she arrives.** `uptime` — the first load figure should
be under about 5. Act 1 takes **~59 seconds** on a quiet machine and **585 seconds** on a
busy one; the same run, measured both ways. Spotlight indexing and a test suite are enough
to do that. If load is high, wait or close things, or say up front that it will take a
couple of minutes.

| symptom | cause | fix |
|---|---|---|
| Optimise stuck on one function for 2+ minutes, CPU idle | a model call hung. Since 075c3de a request is abandoned after 90 s and retried (`SOLSMITH_LLM_TIMEOUT_S`), so a single hang clears itself in about a minute and a half; past that, the server runs one job at a time, so reload + click only gets "already running" | in a terminal: `pkill -f "solsmith.cli serve"; nohup .venv/bin/python -m solsmith.cli serve > workdir/demo-server.log 2>&1 &` — back in ~2s; reload the page and press Optimise again. Not `demo_up.sh`: its pre-flight took 4½ minutes that morning |
| nothing loads at all after the laptop restarted | Neo4j and the server do not start at login | `bash scripts/demo_up.sh` — about a minute, ending in the pre-flight |
| Act 1 takes minutes instead of ~59s | machine load, almost always | `uptime`; Spotlight is the usual culprit. Do not start Docker — it costs ~3 cores at idle |
| "no knowledge graph reachable" in the panel | native Neo4j is not running | `/opt/homebrew/opt/neo4j/bin/neo4j start`, wait ~35s |
| the graph is gone entirely | data directory lost | `cp .neo4j/backup/neo4j-*.dump /tmp/loadsrc/neo4j.dump`, then `neo4j-admin database load neo4j --from-path=/tmp/loadsrc`. Takes about six seconds |
| the page is blank | the tab loaded before uvicorn was listening | reload it; `curl -s -o /dev/null -w '%{http_code}' 127.0.0.1:8000` should say 200 |
| Optimise takes far longer than ~100s | something else is using the CPU — usually a corpus run | if it is `scripts/reproduce.py` (see `workdir/reproduce/campaign.log`), **leave it**: Act 1 takes about two minutes instead of one, which is fine to talk over, and killing an LLM step wastes that day's quota. A stray `run_corpus` from a terminal can be `pkill`ed |
| the panel says a feedback experiment "is measuring the graph" | `run_ablation --graph` is running a feedback sweep | intended: the demo runs on the local index so it cannot contaminate that measurement. The rest of Act 1 is unchanged; say so and move on |
| LLM patcher errors | free-tier quota spent, and it resets at **Pacific** midnight, not local: 12:30 IST while the US is on daylight time, **13:30 IST from 1 November** to mid-March | switch the dropdown to `deterministic`; it needs no key. Same summary line on Vault, a *different story* — read the paragraph below the table first |
| `ServiceUnavailable` from a `--neo4j` CLI command | Neo4j is not running; Act 0 needs it, Act 1 falls back to the local index and says so | `bash scripts/demo_up.sh` |
| `graph_report.py` says `code-layer nodes 0` | the database was emptied or replaced | restore the backup (the row above). Do not start Docker |
| a shell script dies on an arm64 wheel | Intel Homebrew bash under Rosetta | scripts re-exec themselves; see `scripts/e2e.sh` |

**Fall back to `deterministic` only if the key dies mid-demo.** It needs no API key and
no network. Be aware it tells a *different* story on the same contracts: the rule library
writes a correct CEI reorder, so `Staking.claim()` is accepted with the exploit closed and
the summary reads `2/3 accepted, findings 4->3`. On Vault the summary is the same as the
LLM's, `2/4 accepted, findings 5->3`, but the contract-scope round is a no-op instead of a
refusal. That is a better funnel and a weaker argument — nothing gets refused, so the
oracle never visibly does its job. Both re-verified 2026-09-27 on the final pipeline. Use it to keep
the demo alive, not as the version you would rather show.

## One-liner if she asks for the thesis in a sentence

> An LLM optimises gas and repairs vulnerabilities using a knowledge graph of 97,000
> real functions, and every change is kept only if honest users cannot tell the
> difference *and* an attacker who could rob the original no longer can.
