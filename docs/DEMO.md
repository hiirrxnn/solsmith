# Demo script

Twenty minutes, four acts. Each answers one question and ends on a number rather than a
claim. Act 0 is the one to drop if you are running short — Act 1 demonstrates the graph
working, so the others still stand without it.

| | question | where | mins |
|---|---|---|---|
| Act 0 | "you built a knowledge graph — show me" | terminal | 3 |
| Act 1 | "what does it do?" | browser: Vault on LLM, then real hacked contracts | 7 |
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

The pre-flight is seventeen checks — the graph and its code layer, whether a Neo4j Browser is served (if it is not, that is a warning, not a failure), the
server, the front end being uncacheable, LLM quota (three probes, because the free tier's
cap is enforced loosely), the backup dump, every Act 0 and Act 3 command, that the frontier
still moves and both of Act 1's refusals still fire, and the machine's load. It prints the failing command's own output, so a red line tells you what
to do rather than only that something is wrong. On its own: `bash scripts/demo_preflight.sh`.

**The demo runs on the real graph and the real model.** The panel's first line names the
graph it connected to, and the patcher dropdown opens on **LLM** (since 2026-11-26; it used
to open on `deterministic (no API key)`, so a run nobody switched never called the model).
Both degrade rather than fail: with Neo4j down, Act 1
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
done — 3/4 rounds accepted, -2323 runtime, findings 5->2            <- last line
```

If both appear, every part of the demo works. If the first line says *no knowledge graph
reachable*, Neo4j is down — `bash scripts/demo_up.sh`. If the page is blank, the tab loaded
before the server was ready; reload it. If the browser shows an old layout, hard-reload —
it caches `index.html` and that is how the graph line came to be missing once.

Have a second terminal open at the repo root. Have `docs/EXPERIMENTS.md` open in an editor
for the follow-up questions.

> **Footnote — the graph.** It runs natively, and does **not** start with the machine:
> `scripts/demo_up.sh` starts it, or by hand `/opt/homebrew/opt/neo4j/bin/neo4j start`
> (~35s to accept connections), user `neo4j`, password from `.env`. The Homebrew build
> (2026.07.1) answered 403 at <http://localhost:7474/browser/> on 2026-11-15, and served the
> Browser again after a restart on 2026-11-20 -- same build, cause unknown, so the pre-flight
> checks it every time. It holds the full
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

**3. The graph itself, in Neo4j Browser** — optional, and **only if the pre-flight's
`neo4j browser UI` check passed**. It answered 403 on the 2026-11-15 rehearsal and was served
again after a Neo4j restart on 2026-11-20; if the pre-flight warns, skip this step. Step 2
shows the same layers with each query beside its answer, and for a picture
`docs/thesis/figures/kg_reasoning_layer.png` is drawn from the live graph. Otherwise open
<http://localhost:7474/browser/> and **log in before she arrives** (user `neo4j`, password
from `.env`), since fumbling a login live is the one avoidable stumble. Then:

*The reasoning layer — paste this first:*

```cypher
MATCH p=(:Pattern)-[]->() RETURN p
```

Nineteen patterns and about fifty edges (it grows: `FAILED_IN` records what the runs refuted). Point at one edge in particular:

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

*The two layers joined (added 2026-11-20 by `scripts/kg_extend.py`, after the thesis):*

```cypher
MATCH (p:Pattern {id: 'vuln.cei_reorder'})<-[:USED]-(v:Verdict)-[:ON]->(f:Function)
OPTIONAL MATCH (f)-[:LACKS]->(sp:SecurityProperty)
RETURN p, v, f, sp LIMIT 40
```

One repair pattern, the rounds in which the oracle accepted it, the real functions those
rounds repaired, and the property each function lacked. Until this date the pattern layer
and the 97,013 real functions had no edge between them; `scripts/kg_extend.py tour
vuln.cei_reorder` prints the same story as text. Say it is post-thesis work if asked:
no thesis number reads these edges.

*The code layer — then this:*

```cypher
MATCH p=(c:Contract {name:'EtherBank'})-[:DECLARES]->(f:Function)-[:READS|WRITES]->(v:StateVar) RETURN p
```

A real hacked contract from SmartBugs, small enough to read: three functions and the one
balance they all touch. `withdrawBalance` reads *and* writes `userBalances` and makes an
external call -- the reentrancy shape, as a picture. The actor robs this contract, and the
reorder stops it: `EtherBank.withdrawBalance()` is a verified repair.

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
.venv/bin/python -m solsmith.cli frontier fixtures/Staking.sol --steps 5
```

Watch `Staking.claim()` as α moves from 0 to 1:

```
  α=0.0-0.8   CONDITIONAL   cei_reorder
  α=1.0       STRICT        storage_to_memory_cache
```

That is the `CONFLICTS_WITH` edge from step 3, deciding a real plan. Weighted for security
the planner keeps the repair; weighted for gas alone it drops the repair for the rewrite it
conflicts with, and the correctness relation it owes changes with it. Both cannot be
applied, and one objective function picks. GasAgent has no security term and SCPatcher has
no gas term, so neither can produce that row.

Not `Vault.withdraw()`, which this step used to name: its plan is `cei_reorder` at every α.
It used to drop `access_control_modifier` at α=1.0, and it no longer proposes one, because
an address is a role only if something authorises against it (`docs/BUILD_ORDER.md` §13).

**5. Retrieval is graph-weighted, not nearest-neighbour.**

```bash
.venv/bin/python -m solsmith.cli retrieve fixtures/Vault.sol --index .kgindex --neo4j
```

Look at the `d=… → …` column on `Vault.ratio()`: `SafeMath.mul` moves from 1.004 to
**0.148** because the graph has seen that construction 890 times. Vector similarity
proposes; graph frequency decides.

---

## Act 1 — "What does it do?"  (7 min, the browser)

Three runs: the system working, then the oracle refusing, twice. The refusals are on the
rule library, on purpose: they need no key and come out the same every time.

On the page itself: every round has its own card, so a function planned twice (the repair,
then a gas rewrite) shows two cards with one verdict each. Hovering a pill (`CONDITIONAL`,
`T3_SYMBOLIC`, *exploit closed*) gives its one-line definition, which saves defining them
aloud. The clock at the top right counts while a run is in flight, and an LLM run adds its
tokens and its cost to the Result card. Cmd+Enter in the editor runs it.

### The system working: Vault on LLM

Set the patcher to **LLM**, load **Vault**, press **Optimise**. **About a minute** on a
quiet machine with the cache warm: 56-69s across five runs on 2026-10-31.

| | |
|---|---|
| `Vault.withdraw()` | **ACCEPTED**, CONDITIONAL, `T2_FUZZ`, exploit closed |
| `Vault.ratio(uint256)` | **ACCEPTED**, STRICT, `T3_SYMBOLIC`, −188 runtime |
| `Vault <contract scope>` | **ACCEPTED**, STRICT, `T3_SYMBOLIC`: `factory` made `immutable` |
| `Vault.deposit()` | rejected — the patcher returned the source unchanged |
| summary | `3/4 rounds accepted, -2323 runtime, findings 5->2` |

Measured over three runs on the final harness, 2026-10-31: the same four verdicts each
time. The model is an alias, `gemini-flash-lite-latest`, so what it writes can change
underneath you. **Read the diff before she does**, and if the numbers differ, say what you
see rather than this table: every other row of the demo stands without them.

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

If the model also adds `require(msg.sender == factory, ...)` to `withdraw()`, as it did in
September, the round comes back **rejected — honest caller locked out**, and that run is
worth more than the clean one. The attacker can't withdraw either, so the attack half
alone would accept it; one ordinary call to every entrypoint refuses it
(`verify/harness_gen.py`, `render_lockout_tests`). A call that destroyed or emptied the
contract, paid the caller more than it put in, or wrote the caller into a role slot *was*
the vulnerability, and is excluded from that probe by what the original did, never by the
plan. A guard that serves the small call and refuses a large one still passes: that is
what a guard does.

### The oracle refusing: two hacked contracts

Set the patcher to **deterministic (no API key)**. Each takes under a minute.

**Load `WhaleGiveaway1`, press Optimise.** A real honeypot from SmartBugs. `1/4 rounds
accepted`, and the red line under the first round is the point:

> an honest caller was locked out: the original served GetFreebie() and the patch refused it

The rule library put an owner check on the giveaway. It compiles, Slither likes it, and the
exploit is gone, because nobody can call it. A scanner-based tool ships that. Another
round on the same contract, checking an unchecked call, is accepted: one contract, one
patch refused and one kept.

**Load `EtherLotto`, press Optimise.** `0/3 rounds accepted`, and this is the proof tier
earning its place:

> tier 3 proved the two differ, on an input fuzzing did not find: block=..., caller=...,
> time=..., value=0x0a

The storage cache on `play()` compiles, passes the tests, satisfies Slither and survived
4096 fuzz runs. `value=0x0a` is the 10-wei ticket: halmos found the path where the cached
`pot` is stale, the original pays the winner 9 wei, and the patch underflows and reverts.
A tool that stops at its tests ships that patch. Ending on a run that accepted nothing is
fine here; it is what the verifier is for.

**If there is time, or if she knows the hack: load `BECToken`.** A minute or two, and the
one case here with a name. In April 2018 this function was exploited for 10^58 tokens and
exchanges halted trading. Point at `PausableToken.batchTransfer`, accepted with **exploit
closed**:

```solidity
uint256 amount = uint256(cnt) * _value;     // two receivers and 2^255: amount is 0
require(_value > 0 && balances[msg.sender] >= amount);
```

The actor found that with no knowledge of tokens: a correct bound is monotonic, so a call
refused at 2^128 and served at 2^255 can only have wrapped. It sends both, and a function
that simply takes any amount serves both and does not fire. The repair is a real one, a
check on the product. Say the honest part too: the plan also put a reentrancy guard on a
function that makes no external call, which is why the round costs ~22,000 gas.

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
  passes, and the attacker still drains the contract. Parity's `kill()` and `U_BANK.Collect`
  are that, on the rule library. More often the actor cannot reach the bug on the original
  at all, and then the honest answer is *undecided*: the system says it does not know
  rather than calling the repair good, and no repair is counted without a demonstrated
  exploit.

Then the number that makes the case:

> Of 634 patches a real LLM produced, **11 changed observable behaviour for honest
> users** and 27 more locked them out, while still silencing the scanner. A scanner-based
> tool ships all thirty-eight.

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
  two are the same missing piece -- an attack that spans several transactions -- which is
  not built. The two classes that had no pattern at all before late
  October now have one each, `pull_over_push` (denial of service, `DosAuction`) and
  `blockhash_window` (bad randomness), and each repairs a contract the library could not.
- **A repair may refuse more than the original, within limits.** Under conditional
  equivalence a guard is allowed to refuse inputs the original accepted; since 2026-10-04
  it may not refuse an ordinary user's ordinary call that the original served (Act 1's
  `withdraw()`). A guard that serves small calls and refuses large ones still passes, by
  design.
- The binding constraint is **getting the attacker to the bug**, not the patcher. When
  the actor cannot rob the original we record *undecided*, never *fixed*. Much of
  the work since October went into teaching it to get in, which took reentrancy from 19% to
  84% repaired and the actors' own reach to 76% of the contracts they decide across the five
  classes that measurement covers — measured by comparing each contract against itself, where exactly one of two
  contradictory assertions must fail and which one is the measurement.
- The LLM arm needs a paid key to iterate: the free tier's 500 requests a day cover about
  half of one corpus arm, so each LLM measurement takes two days.

### The one number to show if there is time for exactly one

```bash
grep -A2 'shipped' rq4-unchecked/rq4-table.md
```

`no_outer_loop` is the ablation that accepts on precisely what prior work accepts on: a
clean compile, the author's tests, no new Slither finding. On the 52-contract unchecked-call
class it ships **17 patches the full oracle refutes** and 75 it cannot judge -- every one
compiles, passes the tests and satisfies Slither.

For the whole corpus, from `docs/RESULTS.md`:

> A detector-only verifier would ship 338 of the rule library's patches. This system accepts
> **119**, each with its exploit demonstrated and closed. 30 are refuted: 22 lock an honest
> caller out, 5 change what honest users see, 3 leave the attacker winning. Another 188
> are rounds where no actor could show an exploit at all, so we say *undecided*, and a
> detector-based tool says *fixed*. (One more round was inconclusive: 119 + 30 + 188 + 1.)

That is the thesis in one number: 338 against 119. Everything except running the attack
passes those 3 vacuous repairs and calls those 188 repairs.

**If asked why the number moved.** Earlier reports said "74 refutable, 50 of them vacuous",
which overstated the vacuous half: of the 52 rule-library rounds that bucket held on the
post-patterns campaign, 34 were harnesses too large to deploy, 10 lock-outs, 5 a
seed that ran dry, 1 an actor out of gas, and only 2 real (`docs/BUILD_ORDER.md` §14).
Finding that is itself a fair answer to "how do you know your verifier is right": every
verdict that moved was replayed on forge, and each defect has a test that fails without
its fix.

If she pushes on the other six arms: `no_planner` loses 12 of 26 repairs, exactly the twelve
RQ2's security-first composition loses. `no_constraints` loses none now, only work, because a
lock-out follows up without the owner check. `no_code_rag` removes an input the rule library
never reads, and `no_symbolic` is null on the reentrancy class because tier 3 runs on STRICT
rounds and that class's acceptances are repairs. The table says so rather than scoring them
zero.

---

## One thing deliberately left undone

`scripts/e2e.sh` reports `priors: mirror in sync` as **failed**, and that is correct rather
than broken. The graph has learned from its own verified runs and now holds more evidence
than the portable `.ess-priors.json`: see `python scripts/sync_priors.py --check`. That is
drift through ordinary use, which is exactly what the check is for, and rehearsing this
demo adds to it: every Act 1 run that verifies something writes evidence to the graph.

It is not synced on purpose. `.ess-priors.json` feeds pattern ranking, so changing it is
changing a measurement input, and a rehearsal's evidence is not a measurement. The
§14 re-measurement deliberately kept it, so that it differs from Evaluation 3 by the
verifier alone. Sync it only as the first step of a re-measurement that means to, with
`python scripts/sync_priors.py`, never between a campaign and its write-up.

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
| LLM patcher errors | free-tier quota spent, and it resets at **Pacific** midnight, not local: 12:30 IST while the US is on daylight time, **13:30 IST from 1 November** to mid-March | switch the dropdown to `deterministic`; it needs no key. See the paragraph below the table |
| `ServiceUnavailable` from a `--neo4j` CLI command | Neo4j is not running; Act 0 needs it, Act 1 falls back to the local index and says so | `bash scripts/demo_up.sh` |
| `graph_report.py` says `code-layer nodes 0` | the database was emptied or replaced | restore the backup (the row above). Do not start Docker |
| a shell script dies on an arm64 wheel | Intel Homebrew bash under Rosetta | scripts re-exec themselves; see `scripts/e2e.sh` |

**Fall back to `deterministic` if the key dies mid-demo.** It needs no API key and no
network, and the second half of Act 1 uses it anyway. On Vault the summary is `2/4 rounds
accepted, -188 runtime, +400 deploy, findings 5->3`: the rule library has no `immutable`
rewrite, so the contract-scope round is a no-op. Staking is `2/3 accepted, -88 runtime,
+800 deploy, findings 4->3` on both patchers. All re-verified 2026-10-31.

## One-liner if she asks for the thesis in a sentence

> An LLM optimises gas and repairs vulnerabilities using a knowledge graph of 97,000
> real functions, and every change is kept only if honest users cannot tell the
> difference *and* an attacker who could rob the original no longer can.
