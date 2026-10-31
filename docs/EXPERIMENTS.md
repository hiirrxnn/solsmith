# Experiment plan

## RQ1 — Effectiveness  **92 repairs, every exploit proven closed**

Full SmartBugs, 143 contracts nobody selected, both patchers. The current figures are the
generated funnel and per-class tables below; everything in this section under a *recorded*
heading is kept as it was measured, because this file is a lab notebook and a superseded
result is evidence about the project rather than an error to overwrite.

### Recorded 2026-09-08 — 91 contracts, 9 classes

Superseded. This run covered **nine of the ten classes**; `unchecked_low_level_calls` was
excluded because the LLM arm exhausted the free-tier daily quota partway through it (20 of
its 52 contracts died with `daily free-tier quota exhausted`, limit 500/day). The
deterministic arm completed all ten. Excluding a class beat reporting an arm that ran out
of requests halfway. Both arms have since run all 143 contracts without a quota failure.

| | attempts | no-ops | verified | survival | benign divergence | exploit not closed |
|---|---:|---:|---:|---:|---:|---:|
| deterministic | 26 | 207 | 6 | 23.1% | 1 | 19 |
| LLM (`gemini-flash-lite`, T=0) | 164 | 45 | **7** | 4.3% | **69** | 88 |

Every verified repair closed a demonstrated exploit, all at `T2_FUZZ`.

**The LLM earns its place, and narrowly.** *(As recorded. This conclusion did not
survive the targeting fixes of 2026-09-10 — see RQ4a below, where the verified set is no
longer a superset and the rule library repairs 77 contracts to the model's 59.)* Its verified set
is a strict superset of the rule-based patcher's — the same six plus `list_dos.sol`, a
denial-of-service contract no hand-written rule covers. That is the case for a model: 207
no-ops become 45, because a rule library cannot anticipate the shapes real code takes.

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

Per-class, deterministic arm, seven of the ten classes. *(As recorded. Superseded by the
targeting fixes of 2026-09-10; the current figures are the generated `per_class` table in
the next section, and they are much higher — `reentrancy` 19% → **71%**,
`unchecked_low_level_calls` 2% → **54%**, `access_control` 0% → **44%**, `arithmetic`
0% → **33%**. This table is kept because the paragraph below it is the reasoning those
fixes overturned, and that is worth being able to read.)*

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

*(That paragraph was wrong, and wrong in an instructive way. The zeros were not the rule
library's coverage — they were `select_target` repairing the wrong contract in a
multi-contract file. Four classes went from 0% to between 33% and 54% without a single
new rule being written. "The patcher cannot do this" is the most comfortable explanation
available for a zero, and it was reached here without checking which contract the patcher
had been pointed at.)*

Artefacts: `rq1-smartbugs-deterministic.json`, `rq1-smartbugs-llm.json`, and the
single-class pair `rq1-reentrancy-{deterministic,llm}.json`, which completed without
hitting quota. The LLM arm was once committed as `rq1-smartbugs-llm-partial.json`, named
for what it was; it finished over two quota days with `--resume` and the partial file was
removed once it became a byte-identical copy of the complete one.

**Operational note for reruns.** `gemini-3-flash-preview` allows **20 requests/day** on
the free tier and `gemini-flash-lite-latest` allows 500; a full-corpus LLM arm needs
roughly 400. The daily cap is reported as a 429 carrying a `retryDelay` hint, so without
`_is_daily_quota` the retry logic waits politely and then records the exhaustion as the
contract's outcome -- 20 contracts would have appeared as unpatchable rather than
unattempted.

### Current corpus result

Full SmartBugs, 143 contracts, deterministic patcher:

<!-- BEGIN GENERATED: funnel -->
```
discovered 143 -> parsed 140 -> compiled 139 -> planned 137 -> patched 103 -> verified 103
```

Of the 103 verified, **92 are repairs** -- an exploit demonstrated on the original and closed by the patch -- and 11 verified on a gas optimisation alone.
<!-- END GENERATED: funnel -->

94 exploits demonstrably closed, 128 findings resolved. Every repair is at T2_FUZZ; tier 3
settles 13 gas rounds.

<!-- BEGIN GENERATED: per_class -->
| class | n | planned | repaired | rate | optimised only |
|---|---:|---:|---:|---:|---:|
| `unchecked_low_level_calls` | 52 | 51 | 42 | **81%** | 2 |
| `reentrancy` | 31 | 29 | 26 | **84%** | 0 |
| `access_control` | 18 | 17 | 11 | **61%** | 3 |
| `arithmetic` | 15 | 15 | 9 | **60%** | 2 |
| `bad_randomness` | 8 | 8 | 2 | **25%** | 2 |
| `denial_of_service` | 6 | 6 | 1 | **17%** | 0 |
| `other` | 3 | 3 | 1 | **33%** | 1 |
| `front_running` | 4 | 4 | 0 | 0% | 1 |
| `short_addresses` | 1 | 1 | 0 | 0% | 0 |
| `time_manipulation` | 5 | 3 | 0 | 0% | 0 |
<!-- END GENERATED: per_class -->

Ten verified became forty-eight through nine fixes, none of which touched patch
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
6. **The chain started at timestamp 1.** A cooldown written as
   `now >= lastWithdraw[msg.sender] + 1 weeks` compares against a zero-valued mapping
   entry, so it needs `now >= 604800` and fails for the whole run -- no contract gating
   on an interval since "never" was reachable. `etherstore` is that shape.
7. **The arithmetic actor was blind to underflow, which is half its class.** Its probe
   established which word an entrypoint accumulates into by looking for a slot that
   *increased*; `count -= input` decreases it, so the probe returned "nothing
   accumulates" and gave up before trying anything. `arithmetic` went 20% -> **27%**.
8. **Actor reach**, below.

Rejections are now `patcher no-op` 291 -- the ablation arm's own limit -- against 55
undecided, 46 genuinely unclosed exploits and 6 benign divergences. The forty-six
unclosed are repairs demonstrably ineffective rather than untested -- a bucket that read
as empty until one actor's blindness stopped speaking for the whole round.

### RQ4a — does the LLM patcher earn its place?

Both arms over all 143 SmartBugs contracts, complete and uncontaminated -- the LLM arm
ran every contract with no quota failures, at temperature 0.

<!-- BEGIN GENERATED: arms -->
| arm | attempts | no-op | verified | survival | exploits closed |
|---|---:|---:|---:|---:|---:|
| deterministic | 354 | 389 | **119** | **33.6%** | 94 |
| LLM | 541 | 154 | 117 | 21.6% | 60 |
<!-- END GENERATED: arms -->

<!-- BEGIN GENERATED: rejections -->
| why a round was rejected | deterministic | LLM |
|---|---:|---:|
| no rule / no change | 389 | 154 |
| undecided (actor could not exploit the original) | 188 | 208 |
| refuted -- patch left the exploit open | 3 | 30 |
| refuted -- behaviour changed on honest input | 5 | 24 |
| refuted -- locked an honest caller out | 22 | 8 |
| rejected -- the patched contract does not compile | 0 | 114 |
<!-- END GENERATED: rejections -->

<!-- BEGIN GENERATED: overlap -->
> **These arms were measured on different revisions** — `deterministic` at 3345240 (pipeline 0a9061b45a13544b), `llm` at 4972f7e (pipeline 8222b178dd691152).
> **These arms were measured with different settings** — `timeout` deterministic=2700.0, llm=1800.0. Rows that put two arms side by side are comparisons, and a comparison needs the same code and the same settings on both sides; treat the cross-arm figures as provisional until every arm is re-run to match. This banner disappears on its own when they do.

Verified sets: **80 in common**, 23 only the rule library, 6 only the model (`0x7541b76c`, `crypto_roulette`, `etherpot_lotto`, `lottery`, `odds_and_evens`, `spank_chain_payment`).
<!-- END GENERATED: overlap -->

**The model's breadth is real.** No-ops fall from 389 to 154: a rule library cannot
anticipate the shapes real code takes, and its rules leave 389 of 743 rounds with nothing
to apply. What that reach is worth, counted by repairs rather than by verified rounds, is
one contract: 58 are repaired by both, 19 by the rule library alone, and only `0x7541b76c`
(U_BANK) by the model alone -- a contract the deterministic CEI rule *declines*, because
its state write sits inside the call's success branch. The model wrote a repair for a
shape a line-moving rule correctly refuses to touch. The nine contracts the overlap above
lists as the model's alone are that repair plus gas optimisations verified on their own.

**Its faithfulness, measured this way, now matches the rule library's.** 24 of 541
attempts -- **4.4%** -- changed observable behaviour on honest input, against the rule
library's 15 of 335, which is 4.5%; a further 8 locked an honest caller out, against 9.
Those patches compile and they silence the detector. At Evaluation 2 the model's rate was
twice the rule library's (33 of 506 against 8 of 255); the gap closed from the rule
library's side, as its new rules were tried in places where they change what an honest
caller sees, and refused.

**This section's conclusion reversed on 2026-09-10, and the reason is not the model.**
It previously read "the LLM earns its place, and narrowly", on a verified set that was a
strict superset of the rule library's. Before `select_target`, the subject of a repair was
whichever contract happened to be declared first in the file; a model that rewrites the
whole file sometimes repaired the right one by accident, and a rule that edits one named
function could not. Pointed at the contract that actually ships, the rule library verified
63 to the model's 42 at the time. The model's own absolute numbers stayed in a narrow band
across the re-measurements of that month (39, 35, 45, 44, 42); almost all of the change in
the comparison was the rule library gaining. Both have risen since -- 73 to 55 at
Evaluation 2, 77 to 59 at Evaluation 3, counted by repairs -- and the gap between them has
stayed near twenty.
<!-- prose-check: historical -->

**Survival rate is the number to report: 31.6% against 21.6%.** More attempts is not more
repairs; the model attempts 1.61x as often and repairs 23% *fewer*, 59 contracts against
77. A stronger model
raises the denominator, and only a more faithful one raises the ratio. Report repair
counts and this is invisible.

The honest summary for the thesis: the model is worth having for coverage and is not
worth trusting without the verifier. Which is the argument the whole system makes.

Caveat: an LLM is not deterministic even at temperature 0 -- an earlier reentrancy-class
pair verified 6 and then 5 -- so treat per-class counts as +/-1.

### Two classes where every repair is vacuous, and the verifier says so

`bad_randomness` and `time_manipulation` verify nothing **with the LLM patcher either**,
and the reason is now visible rather than assumed. Run on those classes alone, at
temperature 0:

```
bad_randomness       0 verified   17 undecided   2 refuted   1 benign divergence   15 no-op
time_manipulation    0 verified    2 undecided   1 refuted                          2 no-op
```

The refutations are the interesting part. On the contracts where the actor *can*
demonstrate the exploit, the model writes a patch and the adversary still wins.

That is a property of the class rather than of the model. `ether_lotto` decides its
winner with `uint(sha3(block.timestamp)) % 2`, and the adversary **chooses the
timestamp** -- a proposer picks it within a tolerance. No rewrite confined to that
function can close it: the entropy has to come from somewhere the attacker does not
control, which means commit-reveal, a VRF or an oracle, and all three are structural
changes spanning several functions and at least two transactions. A single-function
patcher will always produce something vacuous here, and a detector will always be
satisfied by it, because the pattern it matched on is gone.

**This is the existential obligation earning its place on a class where nothing else
would.** Slither stops complaining. Behaviour on honest input is unchanged. Every check
short of "can the attacker still win?" passes. The only thing that refuses these patches
is running the attack.

For the thesis this is a bounded, honest scope statement: SolSmith repairs classes whose
fix is expressible as a local rewrite, and correctly refuses to claim the others rather
than reporting them fixed.

### How much a single LLM run is worth: not much

Two runs of `unchecked_low_level_calls` (52 contracts), **identical pipeline code,
identical corpus, temperature 0, neither truncated by quota**:

| run | rounds | no-op | undecided | refuted | benign div | verified |
|---|---:|---:|---:|---:|---:|---:|
| A | 70 | 16 | 38 | 7 | 4 | **5** |
| B | 56 | 8 | 33 | 4 | 4 | **7** |

**Verified varies by 40% and the number of rounds attempted by 25%.** Temperature 0 does
not make this pipeline deterministic: the provider's sampling is not reproducible, and
every different patch changes what the next round plans, so the divergence compounds
down the funnel rather than averaging out.

Three consequences, and they are not small.

**A single-run LLM number is not evidence of anything at class granularity.** An earlier
revision of this file compared 10 verified in one run against 5 in another and read a
regression into it; the range across identical-code runs covers both. Any claim about
the LLM arm needs repeated runs and a reported range.

**The deterministic arm is the load-bearing measurement**, and that is a feature rather
than an apology. It is exactly reproducible, so a change of one verified contract in it
is a real change; the LLM arm is what establishes that a model behaves the same *way*,
not what establishes by how much.

**RQ4's shape survives, its precision does not.** The finding is that the model attempts
far more and verifies fewer, with a quarter of its patches breaking honest behaviour --
a gap of 35% survival against 18%, which is much larger than this variance. Reporting
"the LLM verified 39" as a point estimate is not defensible; reporting "roughly half the
survival rate of the rule library, across every run we have" is.

### The largest class, and an unmeasured fix

`unchecked_low_level_calls` is 52 contracts -- 36% of the corpus -- and sits at 19%. The
two arms fail there for opposite reasons, which is worth separating:

| | rounds | no-op | undecided | refuted | verified |
|---|---:|---:|---:|---:|---:|
| deterministic | 119 | **97** | 4 | 7 | 10 |
| LLM | 78 | 12 | **44** | 7 | 10 |

The rule library simply has nothing to say about most of these contracts. The model has
plenty to say and cannot get the question asked.

**The actor was modelled as the wrong party.** In this class the adversary is the
*callee*, not the caller: the payout is triggered by a legitimate operation -- often an
owner-only one, as in `TokenBank.WithdrawToken(address token, uint256 amount, address to)`
-- and the bug is that the contract records it as done while the recipient refused. An
actor confined to calling as itself is stopped by `onlyOwner` before the send is ever
attempted.

The privileged addresses are already in hand, since the harness passes every actor the
target's first storage words, so the actor now retries while impersonating each
address-shaped hint. Both contracts are driven identically.

**This is committed and unmeasured.** The deterministic arm barely exercises that actor
-- 97 of its 119 rounds are no-ops -- and shows no change at 45 verified. The LLM class
run aborted on the daily quota with 6 of 52 contracts unattempted, and a truncated arm
cannot be compared with a complete one. It is recorded here as a hypothesis with its
reasoning, not as a result.

### The bottleneck is actor reach, and it is measurable

Splitting the adversarial failure by *which assertion failed* changes the reading of the
whole corpus. The harness asserts the original is exploitable before asserting the patch
closes it, and only the second is evidence about the repair:

```
patcher no-op                          199     (ablation arm has no rule)
equivalence: actor blind (undecided)    57     (no actor could exploit the ORIGINAL)
equivalence: exploit not closed         29     (an actor did; the patch did not stop it)
equivalence: benign divergence            5
```

Splitting the adversarial failure by *which* assertion fired is what makes this readable
at all. The harness asserts the original is exploitable before asserting the patch closes
it, and only the second is evidence about the repair.

**A correction worth recording, because it was mine.** An earlier revision of this
section read "all 116 were actor blindness, none was a failed repair", and that was wrong
for a reason that had nothing to do with the patcher. `adversarial_blind` was set by *any*
actor reporting "original was not exploitable" — and a multi-actor harness routinely has
one actor that cannot reach a given contract's bug alongside one that can. Rounds where a
second actor **did** rob the original and the patch **failed to stop it** were still filed
as undecided. Requiring that *no* actor reached the bug moves 22 of them into
`exploit not closed`, where they belong.

So the honest picture is not "the verifier has never refuted a repair". It is:

* **57 rounds undecided** — no actor could pose the question, and nothing is claimed;
* **25 rounds refuted** — an actor robbed the original and the patch did not stop it;
* **6 benign divergences** — the patch changed what honest users see.

The first bucket is still the largest, so the honest denominator for any repair-rate
claim is *contracts whose exploit an actor can demonstrate*, not *contracts in the
corpus*. What that bucket means has changed, though: with reach re-measured at 78% in
isolation, an undecided round is no longer evidence that the actor cannot do the job. It
is evidence that this pipeline did not get the actor to it. But the second bucket is not empty, and
saying it was overstated the verifier's record. A measurement that never refutes anything
should have been suspicious rather than reassuring.

### What the funnel used to measure

Before the gas probe stopped importing the contract by type, the reentrancy class produced
**24 compile rejections and 0 patched** -- because forge-std floors at 0.8.13 and 142 of
143 SmartBugs contracts are 0.4.x, so the *harness* could not build and the loop reported
it as "patched contract does not compile". The obvious reading, that the model cannot
write valid legacy Solidity, was wrong. Every number above was unreachable until that was
fixed.

### Single-class detail: reentrancy

Superseded, kept for the temperature finding. On the final pipeline the reentrancy class
verifies 22 under the rule library and 23 under the LLM (docs/RESULTS.md). The 31-contract
reentrancy class run on its own, without the quota truncation that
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

<!-- BEGIN GENERATED: reach -->
| class | n | fires | blind | undecided | reach (of decided) |
|---|---:|---:|---:|---:|---:|
| `access_control` | 18 | **11** | 5 | 2 | 69% |
| `unchecked_low_level_calls` | 52 | **41** | 10 | 1 | 80% |
| `reentrancy` | 31 | **26** | 3 | 2 | 90% |
| `bad_randomness` | 8 | **2** | 5 | 1 | 29% |
| `time_manipulation` | 5 | **0** | 2 | 3 | 0% |

**80 exploits demonstrated, 105 of 114 contracts decided.**
<!-- END GENERATED: reach -->

**Generated from `attackers.json`, and generating it forced the re-run that produced
these numbers.** The hand-written table carried `access_control` at 9 fires / 53% and
`unchecked_low_level_calls` at 23 / 49%, each annotated "(was 35%)" and "(was 34%)" --
and those parenthesised figures were what the committed artefact actually held. Two rows
had been updated by hand after the synthesis fixes described below and the artefact was
never regenerated, so the table summed to 41 fires while the paragraph beneath it said 31.

Re-running the script settled it, and the hand-written figures were not optimistic but
**badly pessimistic**. The September re-run put reach on `reentrancy` at 86%, not the 24%
in the stale artefact or the 53% the table claimed, and on `unchecked_low_level_calls` at
89%, not 34% or 49%: **79 exploits demonstrated where the committed artefact showed 31.**
The actor work described below landed and nobody had measured how much. Those September
figures were unseeded single samples; the table above is the seeded Evaluation 3 run, and
it moved by one contract from Evaluation 2's (72 fires to 73: `proxy.sol` now falls to the
delegatecall-takeover actor).
<!-- prose-check: historical -->

**And this reopens a question the corpus runs had seemed to settle.** The actors reach
72% of these contracts *in isolation*, yet the full-corpus run still records 133 rounds
undecided because no actor could rob the original -- 40% of its attempts, on 73
contracts. The two numbers
are measured differently and the gap between them is now the interesting quantity rather
than reach itself: this script hands `synthesise` a finding it builds by hand and targets
the largest contract in the file, while the pipeline passes Slither's actual findings and
targets the contract under repair. Whatever separates those two is what the pipeline
loses, and it is no longer the actors' capability.

**It loses very little.** First measured 2026-09-18 and regenerated with every campaign
since, intersecting the two per contract rather than comparing counts:

<!-- BEGIN GENERATED: actor_gap -->
| | contracts |
|---|---:|
| contracts with a blind round *and* a firing standalone actor | 44 |
| of those, verified anyway — the blind rounds cost nothing | 43 |
| of those, not verified | 1 |
| verified while the class's actor is blind to them | 8 |
| of those, on a gas rewrite alone — no exploit claimed | 4 |
| of those, repaired — by an actor of another class | 4 |
| **repaired while no actor can exploit them** | **0** |
<!-- END GENERATED: actor_gap -->

The blind rounds land overwhelmingly on contracts that verify anyway: 39 of the 40 had
blind rounds on other functions, which cost nothing. The one that did not is `0x7541b76c`
(U_BANK), and blindness is not what stopped it -- its one decided round was refuted, the
patch leaving the exploit open, and it is the contract the model repairs and the rule
library does not (RQ4a in RESULTS).

The last row is the one that matters. A contract *repaired* while no actor can exploit
it would mean the existential half was discharged against an actor that cannot act --
unsound rather than merely pessimistic. It is zero, and `tests/test_blindness.py` pins it
at zero.

Getting there took a correction. Earlier versions of this table had one row for it,
counted every verified contract against the class's actor alone, and stood beside a
sentence saying the count was zero; the artefacts said 3 at Evaluation 2 and 6 at
Evaluation 3. Split, four of the six are verified on a gas rewrite alone and claim no
exploit, and the other two were repaired by an actor the validator never ran: it built one
finding from the file's class label, while the pipeline picks actors from Slither's
findings and the plan. `lotto.sol`, filed as unchecked calls, fell to the access-control
actor (a stranger draining `withdrawLeftOver`, from `arbitrary-send-eth`), and
`arbitrary_location_write_simple.sol`, filed as access control, to the underflow actor
(`bonusCodes.length--` on an empty array, from `tautology`); both were re-run by hand to
confirm which actor fired. The validator now also runs every actor the pipeline has
wherever the class's own is blind, records that as `any_actor` beside the class verdict,
and the soundness row is counted against it. Every actor together reaches 79 contracts
against the class actors' 73: the two above, three reentrancy contracts, and
`0x52d2e0f9`.

That is worth stating as a process point rather than only a result. The table had been
edited to match what the fixes were believed to achieve, which is the one thing a results
table must never be; had it been generated from the start, the re-run would have happened
months earlier and the improvement would not have gone unrecorded.

Three causes, each found by reading the contracts the actor could not exploit rather than
by guessing:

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

The first pass decided 61 and fired on 20; the gain from there is almost entirely
synthesis defects removed, not cleverer actors.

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

**79 real exploits demonstrated on historically vulnerable contracts** at the latest
measurement, from 20 when this section was first written and 31 in the artefact it was
left with. Before any of it, only the reentrancy actor had ever been shown to fire, on one
fixture. Access-control and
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

**Answered on this system's own output, at full corpus scale, from the committed
artefacts.** A detector-only verifier ships **139 patches from the rule library, 34 of
them refutable** (29 vacuous, 5 benign divergence), and **223 from the model, 80 of them
refutable** (24 vacuous, 56 benign divergence). See docs/RESULTS.md for the table and the
identity it rests on -- equivalence is checked after the compile, the tests and the
Slither delta, so a round rejected on equivalence grounds is one such a system ships.

The interesting part is the asymmetry. The rule library fails *vacuously* (29 of 34) and
the model fails by *breaking honest behaviour* (56 of 80). A prior system could in
principle catch the second with a differential suite over benign inputs; nothing short of
running the attack catches the first. The case for the outer loop is therefore not the
same case against both patchers.

**The external form needs GasAgent's 100-contract set, which is not in hand.**
The internal form is already runnable and answers the same question about this system's
own output: `run_ablation.py --arms full,no_outer_loop`. That arm accepts on exactly what
prior work accepts on -- a clean compile, the author's tests, no new Slither finding --
while the full oracle runs anyway and does not get to decide. Its `unsound` column is the
number RQ3 is after: patches a detector-based verifier would ship that differential
execution refutes.

Two things it does not do, and they should be said rather than left implied. It measures
*our* patches under a weaker oracle, not GasAgent's patches, so it establishes that the
gap exists rather than how large it is for their system. And it shares this project's
patcher, so a rule library's failure modes are not a model's. RQ2 covers the same ground
on one contract with the mechanism visible by hand; this covers it at corpus scale.

## RQ4b — Component necessity (ablations)

**Runnable, and this file used to say otherwise by omission.** `eval/metrics.ABLATIONS`
listed seven arms as a dictionary of English descriptions with nothing behind it, so
"does the planner matter?" had no answer and the seven claimed contributions were seven
design decisions. `solsmith/eval/ablation.py` is the arm definitions;
`scripts/run_ablation.py` runs the corpus once per arm:

```bash
python scripts/run_ablation.py --corpus corpus/smartbugs/reentrancy --jobs 4
```

**Result, 31 reentrancy contracts, deterministic patcher** (`rq4/rq4-table.md`, and
reproduced into docs/RESULTS.md):

| arm | verified | unsound | conflicts | what it establishes |
|---|---:|---:|---:|---|
| `full` | 22 | -- | -- | baseline |
| `no_code_rag` | 22 | -- | -- | nothing: the rule library never reads references |
| `no_constraints` | 22 | -- | -- | 17 undecided rounds become refuted ones |
| `no_safety_edges` | 22 | -- | -- | no effect on this class |
| `no_planner` | 22 | -- | 23 | mechanism fires, no outcome changes |
| `no_outer_loop` | n/c | **14** | -- | **14 refuted patches shipped** |
| `no_symbolic` | n/c | -- | -- | nothing on this class: T3 runs on STRICT rounds, and these are repairs |

Three of the six are null and two of those nulls are *structural* rather than empirical --
the arm removes something this patcher or this corpus never exercised. Saying so beats a
zero, which would read as "the component contributes nothing".

`no_planner` is the interesting null. It selects 23 plans containing a `CONFLICTS_WITH`
pair and changes no outcome at all, contract for contract, because
`gas.storage_to_memory_cache` rewrites only 2 of the class's 156 functions -- so the
pattern the planner should have dropped was never applied. RQ2 is the counterpart, on a
contract where the patcher *can* apply both halves and the pair ships something broken
that every detector calls repaired. Together: the mechanism is necessary and this corpus
cannot demonstrate it.

`no_outer_loop` is the one that pays. It accepts on exactly what prior work accepts on
and ships **14 patches the full oracle refutes**, each of which compiles, passes the
author's tests and satisfies Slither -- with a further 19 acceptances the oracle could
not judge, held apart rather than folded in.

Each arm disables exactly one mechanism, holding corpus, pattern library, patcher and
compiler fixed. Use `--patcher deterministic`: it reproduces exactly, and the LLM arm's
run-to-run variance (40% on verified counts, measured above) is wider than most of the
differences this table is trying to resolve.

**Two kinds of arm, and the distinction decides how to read the table.**
`no_code_rag`, `no_constraints`, `no_safety_edges` and `no_planner` weaken what gets
*proposed*; acceptance is untouched, so their verified counts compare directly with the
full system's. `no_outer_loop` and `no_symbolic` weaken what gets *accepted*, and theirs
do not compare with anything — an arm that checks less accepts more, and reporting that
as a better funnel is the exact error this project exists to refuse.

So `no_outer_loop` runs the full oracle anyway and simply does not let it decide. What it
reports is not how many patches it accepted but **how many of those the oracle refutes**:
patches that compile, pass the author's tests, satisfy Slither and are still wrong. That
is the correctness guarantee prior work actually offers, priced in the currency this
thesis argues for. Likewise `no_planner` records every plan containing a `CONFLICTS_WITH`
pair rather than leaving the reader to infer the mechanism from a worse funnel.

**There is deliberately no `no_kg` arm.** The old list named one, described as "flat RAG
over pattern text, no graph". It cannot be built honestly: the pattern layer *is* the
graph, so removing it leaves no preconditions to filter on, no `MAY_VIOLATE`, no
`CONFLICTS_WITH` and no per-family equivalence mode — the arm would measure the
difference between SolSmith and a text file and attribute all of it to "the KG". What the
graph contributes is separable into five mechanisms and each has its own arm:
`no_constraints` (REQUIRES), `no_safety_edges` (MAY_VIOLATE), `no_planner`
(CONFLICTS_WITH, ENABLES), `no_code_rag` (the code layer's k-NN), `no_feedback`
(FAILED_IN). Five specific losses are a stronger claim than one vague one.

`no_feedback` needs Neo4j and two passes over the same corpus — a `FAILED_IN` edge
written on contract 40 can only change retrieval from contract 41 — so a single no-graph
pass measures nothing and the runner says so rather than printing a zero.

A defect found while building this: **the corpus pipeline only ever learned from
success.** `feed_evidence` ran on every accepted round, while `record_failure` was
reachable only from the LangGraph dual loop, which no experiment drives. Every number in
this file was produced by a system whose contextual blacklist could not fire, and the
`no_feedback` arm would have ablated a component that was already off. `optimise` now
records failures too.

**Re-measured on the final pipeline, the blacklist costs nothing.** At threshold 3 the
full system and `no_feedback` both verify 22 on the reentrancy class, with every
contract's stage, round count and accepted count identical; the mechanism excludes 117
pattern-rounds, hands 72 back, and trades 11 rounds the oracle would have refuted for
no-ops and undecided rounds. The requirement-scoped key -- one breaker per pattern, i.e. a
global blacklist -- takes the same arm to 12. Contextual costs nothing where global costs
ten, which is the design claim, measured.

*Superseded:* the first measurement after the breaker gained a half-open state and a
floor (2026-09-14, before the fuzzer was seeded) put `full` at 16 against 22 and traced
all six lost contracts to rule-library coverage -- `DeterministicPatcher` implements 5 of
16 patterns, so excluding `vuln.cei_reorder` promotes `vuln.nonreentrant_guard`, which it
cannot apply. The coverage mechanism is real, but on the final pipeline it costs no
contract. docs/RESULTS.md has the tables and the LLM arms.

## RQ5 — The gas/security frontier
Sweep α ∈ [0,1] in `PatchPlanner.pareto_frontier`. Plot gas saved against high/medium
findings resolved. No prior system can produce this curve because none optimises both.

Two levels of this exist. `solsmith frontier <file>` shows the *plan* the system would
choose at each α without running it — cheap, and enough to show the family mix shifts.
`scripts/run_pipeline.py --pareto` measures it: eleven values of α, each running the full
pipeline over the bench and reporting the aggregated metrics for that weighting. The
curve for the write-up comes from the second.

## RQ6 — Cost
Tokens and USD per contract, rounds to convergence, wall clock. Run the primary
configuration on an open-weight model; Heimdallr's result on GPT-oss-120B is the
precedent for claiming proprietary models are not required.

**Half of it is measured and in docs/RESULTS.md.** Rounds to convergence: a median of 2
in both arms. Elapsed time: the model costs **10.6x more per verified repair** (3,064 s
against 290 s), which compounds RQ4a rather than restating it -- more attempts, fewer
repairs, and ten times as long for each one obtained. Its median contract is *faster*
than the rule library's and its mean is nine times slower, because a handful retry
against a rate limit for minutes; for a cost question the tail is the bill.

The token and USD half is blocked on one field. `OptimiseReport` counts prompt and
completion tokens and `eval/cost.py` prices them, and `ContractRow` drops them on the way
to the artefact -- so no corpus run has a token column. Closing that needs a re-run of
the LLM arm, which needs quota.

Cost is now actually computed. `ContractResult.usd_cost` was declared, averaged into
`Metrics.mean_usd` and printed in every row of the Pareto sweep — and never assigned, so
the cost of a repair read `$0.00` at every α. `solsmith/eval/cost.py` prices a run from
its prompt and completion tokens, which are now kept separate because they carry
different rates and a blended total cannot be taken apart afterwards. An unpriced model
yields `None`, and one unpriced contract makes the run's mean `None` rather than an
average over the priced subset: *free* and *unknown* are different answers and only one
of them is a number. Prices live in `.model-prices.json` (override with
`SOLSMITH_MODEL_PRICES`) rather than in source, because a rate baked into code is the
same silent-rot failure in slower motion.

## Threats to validity — write these down now

1. **Test-suite availability** biases the eval set toward well-engineered repos, which
   are already gas-conscious. Expect *lower* headline savings than GasAgent's 9.97% on
   arbitrary Etherscan contracts. Say so, and report the two populations separately.
2. **Fuzzing is sampling.** T2 passing is evidence, not proof. Tier 3 settles 13 of the 119
   accepted rounds on the rule library, every one a STRICT gas rewrite, and refutes one the
   fuzzer passed (`EtherLotto.play`). It never decides a repair: it runs on STRICT rounds
   only, because a symbolic engine proving a universal says nothing about an existential
   obligation. So every repair claim in this file rests on sampling plus a demonstrated
   exploit, and only the gas half has proofs. Until §14 of `docs/BUILD_ORDER.md` this
   threat read "the T3 share is zero" and blamed `symbolic_eligible`; the cause was a legacy
   harness with no symbolic twins.
3. **Attribution.** Multi-pattern rounds yield a joint delta. Default attribution is
   biased; `--attribution=loo` is the unbiased-but-expensive alternative. Report both on
   a subset.
4. **Adversarial harness completeness.** `testAdv` proves the specific modelled exploit
   is closed, not that the class is eliminated.
5. **Detector-defined security.** Slither findings are a proxy for vulnerability, the
   same proxy SCPatcher relies on. Manual review of a sample is the mitigation.
6. **The rule library's coverage confounds every arm that changes *which* pattern is
   selected.** `DeterministicPatcher` implements 11 of the pattern library's 19 patterns
   (5 of 16 when this was first written), so a round that selects one of the other eight
   can only no-op. An arm that reorders or
   removes candidates therefore has two ways to lose a repair -- the mechanism was wrong,
   or the mechanism promoted a pattern nothing can apply -- and the deterministic arm
   cannot separate them. Measured on `no_feedback` before the fuzzer was seeded: all six
   repairs it cost then were the second kind (on the final pipeline it costs none).
   `no_planner` and `no_constraints` are exposed to the same confound and returned nulls,
   which is the direction that hides it, since a null looks the same either way. The
   mitigation is to re-run any arm whose conclusion depends on candidate *selection* with
   `--patcher llm`, which can attempt any pattern; arms that only change what is
   *accepted* -- `no_outer_loop`, `no_symbolic` -- are unaffected, and RQ4b's load-bearing
   row is one of those.
