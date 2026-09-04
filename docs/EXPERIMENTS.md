# Experiment plan

## RQ1 — Effectiveness  **41 verified repairs, every exploit proven closed**

Full SmartBugs, 143 contracts nobody selected, both patchers. The table below covers
**nine of the ten classes**; `unchecked_low_level_calls` is excluded because the LLM arm
exhausted the free-tier daily quota partway through it (20 of its 52 contracts died with
`daily free-tier quota exhausted`, limit 500/day). The deterministic arm completed all
ten. Excluding a class beats reporting an arm that ran out of requests halfway.

**91 contracts, 9 classes:**

| | attempts | no-ops | verified | survival | benign divergence | exploit not closed |
|---|---:|---:|---:|---:|---:|---:|
| deterministic | 26 | 207 | 6 | 23.1% | 1 | 19 |
| LLM (`gemini-flash-lite`, T=0) | 164 | 45 | **7** | 4.3% | **69** | 88 |

Every verified repair closed a demonstrated exploit, all at `T2_FUZZ`.

**The LLM earns its place, and narrowly.** Its verified set is a strict superset of the
rule-based patcher's — the same six plus `list_dos.sol`, a denial-of-service contract no
hand-written rule covers. That is the case for a model: 207 no-ops become 45, because a
rule library cannot anticipate the shapes real code takes.

**And it is wrong far more often than it is right.** 164 attempts buy exactly one
additional verified repair. **69 of those patches changed observable behaviour on honest
input**, against the deterministic patcher's 1. They compile. They silence the detector.
A system that verifies with a static analyser ships all sixty-nine. This is RQ2's
detector-blindness result at corpus scale, against a real model, on code nobody chose --
and it is the strongest evidence here that the differential verifier is the contribution
rather than the patcher.

A further 88 were behaviour-preserving but vacuous: the repair written, Slither quiet,
the adversary still draining the contract. Only the existential half of the obligation
catches those, and no prior repair system asks for it.

So the shape of the result is: **a stronger patcher raises the attempt count, not the
accept count.** Breadth is cheap and faithfulness is not. Any future model should be
evaluated on survival rate, not on how many patches it is willing to write.

Per-class, deterministic arm (all ten classes):

| class | n | planned | verified |
|---|---:|---:|---:|
| `reentrancy` | 31 | 94% | **19%** |
| `unchecked_low_level_calls` | 52 | 87% | 2% |
| `denial_of_service` | 6 | 67% | 0% |
| `access_control` | 18 | 89% | 0% |
| `arithmetic` | 15 | 93% | 0% |
| `bad_randomness` | 8 | 100% | 0% |
| `time_manipulation` | 5 | 40% | 0% |

The zeros are honest and mostly the deterministic patcher's: it carries rules for a
handful of patterns, so outside reentrancy it no-ops. The LLM arm reaches 17% on
`denial_of_service` and 19% on `reentrancy`.

Artefacts: `rq1-smartbugs-deterministic.json`, `rq1-smartbugs-llm-partial.json`
(the latter named for what it is), and the single-class pair
`rq1-reentrancy-{deterministic,llm}.json`, which completed without hitting quota.

**Operational note for reruns.** `gemini-3-flash-preview` allows **20 requests/day** on
the free tier and `gemini-flash-lite-latest` allows 500; a full-corpus LLM arm needs
roughly 400. The daily cap is reported as a 429 carrying a `retryDelay` hint, so without
`_is_daily_quota` the retry logic waits politely and then records the exhaustion as the
contract's outcome -- 20 contracts would have appeared as unpatchable rather than
unattempted.

### Current corpus result

Full SmartBugs, 143 contracts, deterministic patcher:

```
discovered 143 -> parsed 140 -> compiled 139 -> planned 120 -> patched 41 -> verified 41
41 exploits demonstrably closed, 27 findings resolved, all at T2_FUZZ
verified / planned  34.2%
```

| class | n | planned | verified |
|---|---:|---:|---:|
| `reentrancy` | 31 | 90% | **65%** |
| `access_control` | 18 | 83% | **44%** |
| `unchecked_low_level_calls` | 52 | 83% | **21%** |
| `arithmetic` | 15 | 93% | **20%** |
| `denial_of_service` | 6 | 50% | 0% |
| `bad_randomness` | 8 | 100% | 0% |
| `time_manipulation` | 5 | 40% | 0% |

Ten verified became forty-one through six fixes, none of which touched patch
generation:

1. **`owner = msg.sender` was read as an authorisation check.** `unprotected_mutation`
   required the function not to touch `msg.sender`, and any read counted -- but assigning
   it in a public function *is* the vulnerability. `vuln.access_control_modifier` was
   therefore never proposed for the class named after it, and no improvement to the
   actors could have mattered. A guard is now a read inside a condition.
2. **One actor per round forced a false choice.** With an overflow guard and an owner
   check planned for the same function, ranking the patterns merely moved which class
   lost: promoting access control took it 0% -> 33% and took `arithmetic` 20% -> 0%. The
   harness now runs one actor per planned repair, and the existential obligation is
   discharged if *any* of them demonstrates divergence.
3. **An unset dependency made both contracts inert.** `render_etch_calls` stubbed every
   hardcoded dependency *address literal*, and missed the shape that dominates: a
   contract-typed state variable with a setter. `LogFile Log;` alongside
   `SetLogFile(address)` is zero on a fresh chain, and a typed call to an address with no
   code reverts -- so `Deposit()` reverted, the attacker could not fund itself, and the
   round was undecided. SmartBugs' PERSONAL_BANK family is exactly this, and it was 49 of
   the 85 reentrancy rounds. Etching `address(0)` unconditionally took `reentrancy` from
   19% to 35%. Both contracts are etched identically, so the comparison stays fair; the
   alternative was comparing two contracts that both did nothing.
4. **The actor brought too little money, and never waited.** A fixed 1 ether wager
   fails any contract with a higher threshold -- U_BANK holds `MinSum = 2 ether` and
   gates withdrawal on `acc.balance >= MinSum`. The thresholds were already in hand: the
   harness reads the target's first storage words and passes them to every actor, and
   nothing used them. Separately, `Put` sets
   `acc.unlockTime = _unlockTime > now ? _unlockTime : now`, so even a zero argument
   locks the deposit until the current second while `Collect` guards on a strict
   `now > acc.unlockTime` -- and funding and draining happen inside one `attack()`, at
   one timestamp. The warp loop cannot help, since it advances time *between* attempts.
   The actor now sizes its stake from the storage hints and advances the clock itself
   through the cheatcode address. `reentrancy` went 35% -> **65%**.
5. **Legacy contracts were deployed without their constructor arguments, and the
   attacker rather than the victim sent the transaction.** Creation bytecode takes its
   arguments as ABI-encoded bytes appended to the code and nothing was appended, so
   `Phishable(address _owner)` was deployed with `owner == address(0)` and its
   `require(tx.origin == owner)` could never pass. Separately, a `tx.origin` check is a
   vulnerability *because* the owner can be induced to call an attacker's contract --
   the harness now sends as itself, since it deploys the target and therefore owns it.
   `access_control` went 33% -> **44%**.
6. **Actor reach**, below.

Rejections are now `patcher no-op` 221 -- the ablation arm's own limit -- against 71
undecided, 3 genuinely unclosed exploits and 2 benign divergences. The three unclosed are
the first repairs this pipeline has ever recorded as demonstrably ineffective rather than
untested.

### RQ4 — does the LLM patcher earn its place?

Both arms over all 143 SmartBugs contracts. The LLM arm aborted on the free-tier daily
quota after 139 contracts, with 3 rows lost at the very end; the runner stops rather than
grinding out identical failures, so the shortfall is visible instead of silent.

| arm | attempts | no-ops | **verified** | benign divergence | actor blind | unclosed |
|---|---:|---:|---:|---:|---:|---:|
| deterministic | 125 | 222 | **26** | 1 | 95 | 3 |
| LLM (`gemini-flash-lite`, T=0) | 187 | 48 | **14** | **51** | 115 | 7 |

Verified sets: 13 in common, **13 only the rule-based patcher got**, 1 only the model got
(`simple_suicide`).

**The model's breadth is real and its faithfulness is not.** No-ops fall from 222 to 48 --
a rule library cannot anticipate the shapes real code takes, and that is the honest case
for a model. But 51 of its 187 attempts, **27%**, changed observable behaviour on honest
input, against the rule-based patcher's single instance. Those patches compile and they
silence the detector. A system that verifies with a static analyser ships all fifty-one.

And the model does not merely add: it *loses* thirteen repairs the rule-based patcher
verified. Attempting more is not the same as repairing more, and on this corpus a
patcher's willingness to write is anti-correlated with its patches surviving.

This replicates the single-class reentrancy result (26 of 69 patches behaviour-changing)
at corpus scale, on nine more vulnerability classes, at temperature 0.

**The metric that follows.** Report *survival rate* -- verified over attempted -- not
repair count. Deterministic 26/125 = 21%; LLM 14/187 = 7%. A stronger model raises the
denominator, and only a more faithful one raises the ratio. That is the number a future
system should be compared on, and it is invisible if you report "repairs produced".

Caveats: the LLM arm is 139/143 contracts, and an LLM is not deterministic even at
temperature 0 -- an earlier reentrancy-class pair verified 6 and then 5. Treat the
verified counts as a range of about ±1 per class.

### A correct fix that bought nothing, and what that says about the numbers

`_actor_arg` gave every uint parameter the wager expression, so `Put(uint _unlockTime)`
was funded with `1 ether` *as a timestamp*: the attacker locked its own deposit until
10^18 seconds after the epoch, and `Collect` -- guarded by `now > acc.unlockTime` -- did
nothing for the rest of the run. The generated payload is now `Put(uint256), 0`, which is
right, and it is verified at the payload level.

**It did not move the corpus number.** Verified went 31 -> 30 and blindness 85 -> 82.
U_BANK stays blind for a further reason not yet diagnosed, and the classes moved by less
than a contract each (`unchecked_low_level_calls` 21% -> 19%, which is 11 contracts
against 10).

Two things follow, and both belong in the write-up.

**Single-run corpus numbers carry run-to-run variation of roughly ±1 verified.** The fuzz
campaign is stochastic and several contracts sit near the boundary. Differences of one or
two should not be reported as effects. The gains worth claiming from this sequence are the
ones that moved a class by a third or more -- `access_control` 0 -> 33%,
`unchecked_low_level_calls` 2 -> 21%, `reentrancy` 19 -> 35% -- not the totals.

**Being right about a mechanism does not make it the binding one.** A deadline is not an
amount and the old behaviour was a defect; fixing it simply revealed that something else
holds U_BANK. Committing it with an honest "no measured effect" is better than quietly
folding it into a headline it did not earn.

### The classes that stay at zero, and why

Four classes verify nothing, and they do so for two quite different reasons. Only one of
them is a limitation of this pipeline.

**`front_running` and `denial_of_service` have no repair pattern at all.** The library
defines seven `vuln.*` patterns and neither class is among them, so no repair is ever
planned and none can be verified. This is a scope statement, not a failure: SolSmith does
not claim to repair these classes, and inventing a pattern to make a table look complete
would be worse than the zero. They belong in Threats to Validity as declared scope.

**`bad_randomness` and `time_manipulation` have a pattern and an actor, and are limited
by both arms in turn.** The deterministic patcher has no rule for
`vuln.replace_weak_randomness` and cannot sensibly have one -- the repair is commit-reveal
or an external oracle, not a line move -- so the ablation arm is structurally 0% there and
the number says nothing. The LLM arm attempts them (14 rounds on `bad_randomness`) and is
refused, 9 of 14 for actor blindness.

Two actor capabilities were added for the shapes that blindness came from, and neither is
yet measured end to end -- the free-tier daily quota was spent on the full-corpus run:

* **The adversary chooses the block number, not only the timestamp.** A proposer picks the
  block it produces, so `block.number % 2 == 0` is arranged rather than waited for.
  `lottery` pays out on exactly that, and the attempt loop rolled only the clock.
* **`replace_weak_randomness` now emits two actors**, because the class covers two shapes:
  a wager taking a number to guess, and a game with no argument at all. `lottery`'s
  `makeBet()` takes no argument, so there is nothing to guess and the wager-shaped probe
  found no entrypoint; the timestamp actor already knows how to place a bare bet.

**Free-tier quota is now the binding constraint on iteration**, not compute. 500 requests
per day covers roughly one full-corpus LLM arm, so a fix and its measurement cannot happen
on the same day. That is a statement about the evaluation loop rather than the system, and
it is the reason to move to a paid key before the next round of experiments.

### The bottleneck is actor reach, and it is measurable

Splitting the adversarial failure by *which assertion failed* changes the reading of the
whole corpus. The harness asserts the original is exploitable before asserting the patch
closes it, and only the second is evidence about the repair:

```
patcher no-op                          245     (ablation arm has no rule)
equivalence: actor blind (undecided)   116     (actor could not exploit the ORIGINAL)
equivalence: benign divergence            2
```

**All 116 were actor blindness. None was a failed repair.** Across 143 contracts the
pipeline has not once produced a patch that an actor demonstrated was ineffective — every
unverified CONDITIONAL round was undecided because the question could not be posed.

That is consistent with the independently measured reach in RQ2b (34% on
`unchecked_low_level_calls`, 35% on `access_control`) and it reframes the headline. Ten
verified repairs out of 143 contracts is not "the method fails on 90% of code". It is:

* where an actor can demonstrate the exploit, the repair verifies or is correctly refused;
* where it cannot, nothing is claimed either way — and that is most of the corpus.

**So the ceiling on verified repairs is set by adversarial actor synthesis, not by patch
generation or by the equivalence check.** That is the single highest-value direction for
further work, and it is a more useful conclusion than a repair rate, because it names the
component to improve. It also means the honest denominator for a repair-rate claim is
*contracts whose exploit an actor can demonstrate*, not *contracts in the corpus* —
reporting the latter charges the patcher for the actor's blind spots.

Reporting both outcomes under one label was doing exactly that, and at 116 rejections it
was the largest single misattribution in the evaluation.

### What the funnel used to measure

Before the gas probe stopped importing the contract by type, the reentrancy class produced
**24 compile rejections and 0 patched** -- because forge-std floors at 0.8.13 and 142 of
143 SmartBugs contracts are 0.4.x, so the *harness* could not build and the loop reported
it as "patched contract does not compile". The obvious reading, that the model cannot
write valid legacy Solidity, was wrong. Every number above was unreachable until that was
fixed.

### Single-class detail: reentrancy

The 31-contract reentrancy class run on its own, without the quota truncation that
affects the full-corpus LLM arm. Deterministic 26 attempts / 6 verified; LLM 69
attempts / 5 verified, 26 benign divergences, 38 vacuous. A second LLM run of the
same class at temperature 0.2 verified 6 rather than 5, which is why the temperature
is now pinned to 0 and settable from the environment.

```
discovered 31 -> parsed 29 -> compiled 29 -> planned 29 -> patched 6 -> verified 6
```

The two contracts that never parse are Slither's limit, not the tool's.

## RQ1 — original plan

Does SolSmith reduce gas and eliminate findings simultaneously?
Headline metric **JOR** (gas fell ∧ findings did not rise ∧ equivalence held).
Report deployment *and* runtime ratios; GasAgent reports deployment only, and the packing
family diverges between the two.

`scripts/run_corpus.py` runs the full pipeline unattended over a corpus and reports a
**funnel** rather than a single rate, because on legacy code most of the loss happens
long before any patch is attempted and one number would attribute all of it to the
patcher. Over all 31 SmartBugs reentrancy contracts (Solidity 0.4.x, no test suites):

| stage | count | share |
|---|---|---|
| discovered | 31 | 100% |
| parsed | 29 | 93.5% |
| compiled | 29 | 93.5% |
| planned | 29 | 93.5% |
| patched | 0 | 0% |
| verified | 0 | 0% |

**Everything up to patch generation works on real legacy contracts.** 29 of 31 scaffold
into a Foundry project, compile under a pragma-selected solc, yield `FunctionFacts`, and
receive a plan from the knowledge graph — unattended, in 39 s across 5 workers. The two
losses are a bare `AssertionError` raised inside Slither's own `slithir` conversion, not
anything this project contributes; they are attributed by *where the exception came from*
rather than by its message, which is empty.

**Patch generation is the whole remaining gap, and the number here measures a stub.**
`--patcher deterministic` is a test double with two regex rules, present so the loop can
be exercised without an API key. Its 102 rejections split 76 "no rewrite produced" and 26
"produced a patch that did not compile" — a rewriter that moves source lines by regex
against 2016-era Solidity. **No claim about SolSmith's repair rate can be made from this
table**; it establishes that every *other* component survives contact with a real corpus,
which is the precondition for the LLM number being meaningful.

Run it with `--patcher llm` and an API key to fill the bottom two rows.

## RQ2 — Is the joint formulation necessary?  **ANSWERED: yes**

**The decisive experiment.** `scripts/run_baseline.py` runs five arms over one contract
with the identical patcher and identical pattern library. The only thing that varies is
whether cross-family edges are consulted, which is what isolates the contribution.

On `bench/staking`, whose `claim()` is simultaneously a storage-caching candidate and a
CEI violation:

| arm | tests | runtime gas | Slither high/med |
|---|---|---|---|
| `joint` | **7/7 ok** | **−88** | 1 → 0 |
| `gas_first` (GasAgent→SCPatcher) | 6/7 **BROKEN** | +0 | 1 → 0 |
| `vuln_first` (SCPatcher→GasAgent) | 6/7 **BROKEN** | +0 | 1 → 0 |
| `gas_first_guarded` | 6/7 **BROKEN** | +0 | 1 → 0 |
| `vuln_first_guarded` | 7/7 ok | −88 | 1 → 0 |

Re-run after the harness and oracle fixes recorded under RQ2b: **identical, arm for arm** —
same pass counts, same gas deltas, same applied patterns. Worth checking rather than
assuming, and worth reporting either way. It reproduces because the discriminator here is
the *author's* test suite, and specifically
`test_claimed_event_reports_post_decrement_total()`; the adversarial oracle is not what
separates these arms, so changing it could not have moved them.

Three results, in descending order of importance.

**1. Sequential composition is lossy in both directions.** Neither order survives. The
gas pass hoists the repeated `totalStaked` reads into a local; the repair pass moves the
state writes ahead of the external call; the surviving `emit` then reports the
pre-decrement total forever. Each rewrite is correct alone and they are wrong together,
which is precisely what a pipeline of two independent passes cannot see.

**2. Every arm reports 1 → 0 high/medium findings.** Slither says all five succeeded,
including the three that ship a broken contract. **A detector-based verifier cannot
distinguish the working contract from the broken one** — a direct empirical confirmation
of SCPatcher's own Threats to Validity, which concedes their approach "risks
patch-overfitting to static detectors without guaranteeing behavioral correctness." Only
differential execution separates the arms.

**3. `MAY_VIOLATE` alone is insufficient, and it is asymmetric in time.**
`gas_first_guarded` keeps the safety edges and still breaks, because you can only violate
a property the function *currently holds* — before the repair runs there is nothing to
protect. `vuln_first_guarded` survives only by accident of ordering. `CONFLICTS_WITH` is
what makes `joint` correct in both orders, because it does not depend on which patch was
applied first. The two edge types are not redundant.

### Control

The same five arms on `bench/vault`, where the two patches land on *different* functions,
are **identical** (8/8, −188, 1 → 0). Sequential composition is lossless when nothing
interacts, and lossy exactly when something does — so the Staking result is a property of
the interaction, not of the baseline implementation.

### Threat to this result

One contract, one antagonistic pair, and a rule-based patcher rather than an LLM. What is
established is that the loss is *real and reproducible*, not how *often* it occurs. The
frequency claim needs the LLM patcher and a corpus, and should not be made until then.

## RQ2b — How far does the adversarial oracle actually reach?

CONDITIONAL equivalence asserts `∃x ∈ Adversarial. C(x) ≠ C'(x)`: a repair only counts if
the exploit it closes was demonstrably open. That obligation is worth exactly as much as
the actor asserting it, and an actor that cannot exploit anything reports every repair in
its class as vacuous. **The failure is silent and conservative** — correct fixes get
rejected, so nothing ever looks broken, it just quietly never works.

`scripts/validate_attackers.py` measures it directly. Each contract is compared against
*itself* under a CONDITIONAL harness, so the adversarial test asserts two contradictory
things about identical code and exactly one must fail. Which one is the measurement:

    "original was not exploitable"          -> the actor cannot reach the bug
    "patched contract remains exploitable"  -> the actor exploited it

Over all 114 SmartBugs contracts in the five classes with an actor:

| class | n | fires | blind | undecided | reach |
|---|---|---|---|---|---|
| `access_control` | 18 | **9** | 8 | 1 | **53%** (was 35%) |
| `unchecked_low_level_calls` | 52 | **23** | 24 | 5 | **49%** (was 34%) |
| `reentrancy` | 31 | **7** | 22 | 2 | 24% |
| `bad_randomness` | 8 | **2** | 5 | 1 | 29% |
| `time_manipulation` | 5 | 0 | 2 | 3 | **0%** |

The two largest classes improved after reach was shown to be the binding constraint on
the whole pipeline. Three causes, each found by reading the contracts the actor could not
exploit rather than by guessing:

* **Array arguments were encoded as scalars.** `_actor_arg` returned a bare
  `address(this)` for `address[]`; `abi.encodeWithSignature` is untyped, so it compiled
  and then encoded a scalar where the callee decodes a dynamic array. The call reverted on
  decode and the actor was blind to every entrypoint taking a list -- which is where batch
  transfers live, and a batch transfer sends to an address the *caller* supplies, the
  strongest position an attacker can hold.
* **The targets were deployed broke.** Value was sent only when the constructor was
  payable, so contracts collecting through a fallback (`phishable`, `mycontract`) held
  nothing and a drain oracle could prove nothing about them.
* **A seized role registered as nothing happening.** `unprotected0.changeOwner(address)`
  hands the contract over without moving a wei, and the oracle checked only destruction,
  emptied balance and profit.

**31 exploits demonstrated, 102 of 114 contracts decided.** The first pass decided 61 and
fired on 20; the gain is almost entirely synthesis defects removed, not cleverer actors.

**Re-measured after the actor-selection fix below: identical, class for class.** That is
the expected result and worth stating, because the two things are independent. This script
hands `synthesise` a finding it builds itself, in the `{detector, target, fn}` shape the
actor table expects, so it has always selected the right actor and always opened the warp
window. What it measures is **actor capability** -- can this actor exploit a contract of
this class -- and that number was never affected. What it does *not* measure is whether
the pipeline can reach the actor, and there the answer was no: see below.

The reentrancy figure held at 7/31 across the oracle tightening described in
[The exploit oracle](#the-exploit-oracle-must-attribute-the-profit), which is the useful
part. Requiring the profit to be *caused* by reentrancy removed a false-positive mode
without costing a single true positive on real vulnerable code.

**`access_control` fell from 47% to 35%, and that is the improvement.** Its old oracle
counted *any call that did not revert* as a successful exploit. Most functions accept an
unauthorised caller and simply do nothing interesting, so that number was inflated with
cases where nothing was exploited. The actor now requires an observable consequence --
the contract has no code left, its balance was emptied, or the attacker came out ahead --
and reports two fewer, sounder results. A reach figure that drops when the oracle is
tightened is the right direction; the earlier one should not be quoted.

**20 real exploits demonstrated on historically vulnerable contracts.** Before this, only
the reentrancy actor had ever been shown to fire, on one fixture. Access-control and
unchecked-call now fire on real code — those two classes were entirely unvalidated.

**`time_manipulation` still never fires.** Of its five contracts, two are correctly
blind, one has no ABI surface at all -- `roulette` plays its game entirely in the
**fallback function**, which cannot be enumerated -- one demands more constructor value
than the harness supplies, and one reverts inside the attempt. Only the first two are
actor failures; the rest are limits of ABI-driven synthesis, and worth separating for
that reason. Any repair
SolSmith proposes for a timestamp-dependent contract will be rejected as vacuous, so the
CONDITIONAL guarantee is bounded to four classes in practice. That belongs in Threats to
Validity.

### The actors were unreachable from the pipeline

The reach table above measures the actors in isolation, and they work. Separately, and
for a long time, **the production pipeline could not select any of them.**

Slither's JSON names the detector `check` and puts the offending function in
`elements[0]["name"]`. Every actor table is keyed on `detector`. `optimise._verify` passes
raw Slither findings straight through, so `f.get("detector")` was always `None` there, and:

* `select_attacker` matched nothing and fell through to the reentrancy actor for **every**
  vulnerability class -- access-control, unchecked-call, weak-randomness and timestamp
  contracts all got an actor that reenters;
* `warp_window_for` never saw a time-sensitive detector, so on the real pipeline the
  timestamp actor never got the warp window that is its entire capability;
* every generated adversarial test documented itself as `? on ?`.

`validate_attackers.py` builds the `detector` shape by hand, which is why the reach
numbers are sound *and* why the gap went unnoticed for so long: the only thing exercising
the actors was the one caller that could not hit the bug. A measurement can be perfectly
valid and still not license the claim people will read into it. The reach table says these
actors work; it never said the pipeline would call them, and it was quoted as though it
had.

`finding_facts` normalises both shapes at the boundary, so this script and its recorded
results stay valid.

### The exploit oracle must attribute the profit

The reentrancy actor defined success as profit alone: fund the target, drain it, check
`balance > before`. That is satisfied by any contract which legitimately pays a yield. The
attacker stakes 1 ether into `Staking`, claims back its stake *plus a reward*, and comes
out ahead against perfectly CEI-ordered code -- so a textbook CEI reorder was rejected as
*"patched contract remains exploitable"*, and `fixtures/Staking.sol` accepted 0 of 3
rounds.

Success now requires the nested call to have been **honoured** as well. Under CEI the
re-entrant `claim()` finds the balance already zeroed and reverts, so no amount of
legitimate yield can register as an exploit. Checked in both directions: the real patch
passes, and a harness built with identical original and patched source still fails as
vacuous.

The other four actors already conjoin their conditions this way -- unchecked-call requires
`reported && balance == before`, and the timestamp and randomness actors send their stake
*inside* the measured window so the comparison is net of it. Reentrancy was the odd one
out because it is the only class where the contract pays an honest participant a positive
return, and profit therefore cannot imply an exploit.

### What was suppressing the actors

Five further defects, each of which made a *correct* repair look vacuous. All five are
silent and conservative -- they reject good fixes rather than accept bad ones, so nothing
ever looks broken and the reach number is simply low.

**Withdrawals were selected by mutability.** "The first non-view, non-payable entrypoint"
reads as a reasonable proxy and is not one: on `PERSONAL_BANK` it picks the setter
`SetMinSum(uint256)` and excludes the real drain `Collect(uint256)` for being payable.
Withdrawals are now identified by *behaviour* -- a body that hands ether to an arbitrary
address -- because names vary (`withdraw`, `Collect`, `CashOut`, `payout`).

**Hardcoded dependency addresses reverted the funding call.** These contracts reference
other deployed contracts by literal address (`LogFile(0x0486cF65…)`), empty on a fresh
chain, and Foundry reverts a typed call to an address with no code. The trace was
`Deposit{value: 1 ether}` reverting with *"call to non-contract address"*. Permissive code
is now etched at every address literal in the source.

**Array, `bytes` and `string` parameters had no data location.** `address[] a2` is a
compile error; `address[] memory a2` is not. That single omission was **32 of the 40**
harness compile failures.

**Payable constructors were deployed with zero value.** `GuessTheRandomNumberChallenge`
does `require(msg.value == 1 ether)`, so deployment reverted, `setUp` never completed, and
the harness reported *zero tests* rather than a failure anyone would notice.

**The harness could not receive ether.** It deploys the contract under test, so it is
frequently that contract's owner, `bank` or beneficiary -- and a test contract with no
`receive` rejects a plain transfer. On `EtherLotto`, `bank.transfer(FEE_AMOUNT)` pays the
deployer, so the *winning* branch reverted and the exploit could never be demonstrated.
The losing branch worked perfectly.

**Adversaries could not choose the block timestamp.** Choosing it *is* the capability
that makes timestamp dependence a vulnerability: a proposer picks it within a tolerance,
so `now % 15 == 0` is a condition the adversary arranges rather than waits for. Every
adversarial attempt now sweeps a 15-second window, which is harmless for the other
classes and necessary for this one.

**Two more actors were hardcoded to `deposit()` / `withdraw()`.** The reentrancy actor
was fixed early; the unchecked-call and access-control actors were not, and between them
they cover 70 of the 114 contracts. Both now build their calls from the ABI. Reach on
`unchecked_low_level_calls` went 28% -> 34% on that change alone.

**The unchecked-call oracle accepted correct behaviour.** It returned true whenever the
target's withdrawal call reported success -- but a contract that *pays properly* also
reports success. The bug is a **silent** failure, so delivery has to be checked too: the
actor now requires the target to report success while its own balance did not move.

**Block-time search ran for every class.** Sweeping the 15-second window multiplies each
adversarial test by 15 for classes that gain nothing from it, and the access-control
actor -- which probes a dozen entrypoints per attempt -- ran out of gas doing so. The
sweep is now enabled only for timestamp- and randomness-derived findings.

**The weak-randomness actor guessed a formula.** It called a hardcoded `draw()` and
compared the return value against one entropy derivation. Nothing in the corpus is shaped
that way -- these contracts *store* the answer and expose a payable guess, returning
nothing. The actor now reads the target's storage, because `private` is compile-time
visibility and not confidentiality, and every slot is public on chain. Profit is measured
**per guess**: summing across the sweep buried a 2 ether win under nineteen 1 ether
losses and reported a successful exploit as a net loss.



Two defects found and fixed while measuring this, both of which had suppressed the actor
entirely:

**Withdrawals were selected by mutability.** "The first non-view, non-payable entrypoint"
reads as a reasonable proxy for a withdrawal and is not one: on `PERSONAL_BANK` it picks
the setter `SetMinSum(uint256)` and excludes the real drain `Collect(uint256)` for being
payable. Withdrawals are now identified by *behaviour* — a body that hands ether to an
arbitrary address — because names vary (`withdraw`, `Collect`, `CashOut`, `payout`) and
mutability does not distinguish them.

**Hardcoded dependency addresses reverted the funding call.** These contracts reference
other deployed contracts by literal address (`LogFile(0x0486cF65…)`), which is empty on a
fresh chain, and Foundry reverts a typed call to an address with no code. The trace was
`Deposit{value: 1 ether}` reverting with *"call to non-contract address"* — the actor
never reached the exploit. Permissive code is now etched at every address literal in the
source. Reach on that contract went from blind to firing.

Undecided cases are dominated by 40 harness compile errors, mostly in
`unchecked_low_level_calls`; that is a synthesis limit, not an actor limit, and is
reported separately rather than folded into the blind count.

## RQ3 — Does correctness verification change the conclusions?
Re-score the baselines under our equivalence oracle. GasAgent reports 82/100 contracts
optimized; the question is how many of those survive differential fuzzing. Any gap here
is a result in itself and is the strongest possible motivation for the outer loop.

## RQ4 — Component necessity (ablations)
`no_kg`, `no_constraints`, `no_safety_edges`, `no_planner`, `no_outer_loop`,
`no_symbolic`, `no_feedback`. Each isolates one claimed contribution.

## RQ5 — The gas/security frontier
Sweep α ∈ [0,1] in `PatchPlanner.pareto_frontier`. Plot gas saved against high/medium
findings resolved. No prior system can produce this curve because none optimises both.

## RQ6 — Cost
Tokens and USD per contract, rounds to convergence, wall clock. Run the primary
configuration on an open-weight model; Heimdallr's result on GPT-oss-120B is the
precedent for claiming proprietary models are not required.

## Threats to validity — write these down now

1. **Test-suite availability** biases the eval set toward well-engineered repos, which
   are already gas-conscious. Expect *lower* headline savings than GasAgent's 9.97% on
   arbitrary Etherscan contracts. Say so, and report the two populations separately.
2. **Fuzzing is sampling.** T2 passing is evidence, not proof. Report the T3 share
   honestly; it will be small.
3. **Attribution.** Multi-pattern rounds yield a joint delta. Default attribution is
   biased; `--attribution=loo` is the unbiased-but-expensive alternative. Report both on
   a subset.
4. **Adversarial harness completeness.** `testAdv` proves the specific modelled exploit
   is closed, not that the class is eliminated.
5. **Detector-defined security.** Slither findings are a proxy for vulnerability, the
   same proxy SCPatcher relies on. Manual review of a sample is the mitigation.
