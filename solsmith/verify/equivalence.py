"""Outer loop: tiered behavioural equivalence checking.

This module is the thesis's core claim. Prior systems check a *proxy* for correctness:

    SCPatcher   re-runs Slither and calls the patch repaired. Their own Threats to
                Validity concedes this "risks patch-overfitting to static detectors
                without guaranteeing behavioral correctness".
    GasAgent    generates a differential suite with an LLM and fuzzes it. Better, but
                the oracle is undifferentiated: it cannot express that a security
                repair is *supposed* to change behaviour.
    SolAgent    requires the unit tests to pass. Passing the tests the author happened
                to write is much weaker than behaving identically.

SolSmith checks the relation the patch actually owes, and escalates:

    T1  STATIC     Slither delta: no new high/medium finding; every targeted detector
                   silenced. Cheap, runs every round, catches gross damage.
    T2  DYNAMIC    Differential fuzzing of original against patched over a shared input
                   stream, comparing returndata, full storage image, event log and
                   revert status.
    T3  SYMBOLIC   Bounded symbolic equivalence (hevm / halmos) for functions inside a
                   complexity budget. Where it succeeds the result is a proof over the
                   whole input domain, not a sample of it.

Escalation is monotone and T3 failure to *conclude* (timeout, unsupported opcode) is
never treated as a failure to *verify* -- the report degrades to the strongest tier that
did conclude, and the tier is recorded on the Instance so downstream ESS values can be
filtered by evidence strength.

Mode selection comes from Plan.required_mode():

    STRICT       forall x. C(x) == C'(x)
                 for pure optimization rounds.

    CONDITIONAL  forall x in Benign.     C(x) == C'(x)      (no collateral damage)
                 exists  x in Adversarial. C(x) != C'(x)    (the fix actually bites)
                 for rounds containing a repair. The existential half has no analogue
                 in any of the four source systems, yet without it a "repair" that
                 changes nothing passes every check they run.
"""
from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from ..config import CONFIG
from ..kg.schema import EquivalenceMode
from .forge import fuzz_seed_args


class Tier(str, Enum):
    T1_STATIC = "T1_STATIC"
    T2_FUZZ = "T2_FUZZ"
    T3_SYMBOLIC = "T3_SYMBOLIC"


class Outcome(str, Enum):
    HOLDS = "HOLDS"                 # relation verified at this tier
    VIOLATED = "VIOLATED"           # counterexample found
    INCONCLUSIVE = "INCONCLUSIVE"   # timeout / unsupported / not attempted


@dataclass
class TierResult:
    tier: Tier
    outcome: Outcome
    detail: str = ""
    counterexample: dict | None = None
    elapsed_s: float = 0.0


def _terse(detail: str, limit: int = 200) -> str:
    """The actionable line of a compiler or solver transcript.

    Errors land at the end and the interesting one is usually the first `Error:` line,
    so scan from the bottom and prefer that over whatever the tool printed last.
    """
    lines = [ln.strip() for ln in detail.strip().splitlines() if ln.strip()]
    if not lines:
        return "(no detail)"
    chosen = next((ln for ln in lines if ln.startswith(("Error", "error["))), lines[-1])
    return repr(chosen[:limit])


@dataclass
class EquivalenceReport:
    mode: EquivalenceMode
    tiers: list[TierResult] = field(default_factory=list)
    benign_equivalent: bool = False
    adversarial_divergent: bool | None = None   # only meaningful in CONDITIONAL mode
    # True when the actor could not exploit the *original*. The obligation is then
    # undecided rather than refuted: nothing was learned about the repair, and treating
    # it as a failed repair is how an actor's blind spot becomes a claim about patch
    # quality.
    adversarial_blind: bool = False
    # True when the benign half failed because the patch refused an ordinary call the
    # original served (`testDiffLockout_*`). A kind of benign divergence, kept apart
    # because it is the one the narrowing relation used to let through, so a re-run can
    # count how many accepted repairs were lock-outs.
    locked_out: bool = False

    @property
    def strongest_conclusive(self) -> Tier | None:
        order = [Tier.T3_SYMBOLIC, Tier.T2_FUZZ, Tier.T1_STATIC]
        for t in order:
            for r in self.tiers:
                if r.tier is t and r.outcome is not Outcome.INCONCLUSIVE:
                    return t
        return None

    @property
    def verified(self) -> bool:
        if any(r.outcome is Outcome.VIOLATED for r in self.tiers):
            return False
        if not self.benign_equivalent:
            return False
        if self.mode is EquivalenceMode.CONDITIONAL:
            # A repair that leaves the exploit path unchanged has not repaired anything.
            return self.adversarial_divergent is True
        return True

    @property
    def verdict(self) -> str:
        """`upheld`, `refuted` or `undecided` -- three answers, not two.

        `verified` is a bool and therefore conflates "the oracle says no" with "the
        oracle could not say", which is the same conflation that had 22 real refutations
        filed as actor blindness (see docs/EXPERIMENTS.md). Gating acceptance on a bool
        is right -- an unverified patch is not applied either way -- but *counting* is
        not: an arm that reports "patches the oracle refutes" must not include rounds
        where the harness failed to compile, or infrastructure failure inflates a
        headline finding.

          upheld     the relation was checked and holds
          refuted    a counterexample exists: honest behaviour changed, or an actor
                     robbed the original and the patch did not stop it
          undecided  no tier concluded, or no actor could pose the question at all
        """
        if any(r.outcome is Outcome.VIOLATED for r in self.tiers):
            return "refuted"
        if self.strongest_conclusive is None:
            return "undecided"
        # `verified` is checked before blindness, and the order is the whole subtlety.
        # A multi-actor harness routinely has one actor that cannot reach this contract's
        # bug alongside one that can, so `adversarial_blind` and `adversarial_divergent`
        # are both set on the same round. If the relation was established, some actor
        # demonstrated the exploit and the patch closing it; another actor's blind spot
        # does not unestablish it. Testing blindness first reported 22 of the reentrancy
        # class's verified repairs as undecided.
        if self.verified:
            return "upheld"
        if self.mode is EquivalenceMode.CONDITIONAL and self.adversarial_blind:
            return "undecided"
        return "refuted"

    def summary(self) -> str:
        tier = self.strongest_conclusive
        bits = [f"mode={self.mode.value}",
                f"tier={tier.value if tier else 'NONE'}",
                f"benign_equiv={self.benign_equivalent}"]
        if self.mode is EquivalenceMode.CONDITIONAL:
            bits.append(f"adversarial_divergent={self.adversarial_divergent}")
            if self.adversarial_blind:
                bits.append("adversarial_blind=True")
            if self.locked_out:
                bits.append("locked_out=True")
        if tier is None:
            # Nothing concluded. The interesting fact is then *why* -- nearly always a
            # harness that failed to compile or a solver that gave up -- and it lives in
            # the tier's `detail`, which this line used to drop. "tier=NONE" alone turns
            # a one-line fixable error into an unexplained rejection, and the point of a
            # tiered verifier is to say which tier declined and on what grounds.
            for r in self.tiers:
                if r.detail:
                    bits.append(f"{r.tier.value.lower()}={_terse(r.detail)}")
                    break
        return " ".join(bits)


def static_tier(delta) -> TierResult:
    """Tier 1 as a recorded result rather than an unattributed rejection.

    `optimise` has always run the Slither delta and rejected a round that introduces a
    finding. It left no trace: a rejection *by tier 1* and a round where nothing
    concluded were both `tier=None`, so the tier that refuted the patch could not be read
    off the report -- while the module docstring above describes three tiers and
    `strongest_conclusive` ranks all three.

    A clean delta is INCONCLUSIVE, deliberately. "No new high or medium finding" is not a
    proof of behavioural equivalence, and returning HOLDS would let `strongest_conclusive`
    answer T1 whenever the fuzzer was inconclusive -- crediting a static check with
    establishing equivalence, which is the over-claim the tiering exists to prevent. It
    also keeps `outcome.tier` reporting T2 or T3 on every ordinary round, so recording
    this moves no measured number.
    """
    if delta.has_regression:
        return TierResult(Tier.T1_STATIC, Outcome.VIOLATED, detail=delta.summary())
    return TierResult(Tier.T1_STATIC, Outcome.INCONCLUSIVE, detail=delta.summary())


@dataclass
class ComparisonPolicy:
    """What counts as 'the same observable behaviour'.

    `compare_revert_data` is switched off when a plan includes gas.custom_errors, which
    intentionally rewrites revert payloads. Making this explicit avoids the alternative
    of silently weakening the oracle for every contract.

    Every field gates an assertion in the generated harness -- see
    `harness_gen._strict_comparisons` and its two siblings, which are the only readers.
    The policy used to be serialised into a `SOLSMITH_COMPARE_POLICY` environment
    variable for `forge test`, which nothing on the other side read; the harness is the
    artefact that actually runs, so the policy now reaches it by shaping the source.

    Gas is deliberately absent. An `ignore_gas` flag lived here, defaulting to True, and
    could not meaningfully be False: gas differing between the two contracts is the
    entire point of the project, and this oracle never compares it. A flag with one
    reachable value is documentation wearing a field's clothes, and `for_plan` could set
    it and be believed.
    """
    compare_returndata: bool = True
    compare_storage: bool = True
    compare_events: bool = True
    compare_revert_status: bool = True
    compare_revert_data: bool = True

    @classmethod
    def for_plan(cls, pattern_ids: list[str]) -> ComparisonPolicy:
        p = cls()
        if "gas.custom_errors" in pattern_ids:
            p.compare_revert_data = False
        if "gas.bitmap_role_packing" in pattern_ids:
            # public getter ABI changes; the harness compares role semantics via an
            # adapter rather than raw getter returndata.
            p.compare_returndata = False
        return p


class EquivalenceVerifier:
    def __init__(self, project_root: Path, symbolic_timeout_s: int = 120,
                 fuzz_runs: int = 4096):
        self.root = Path(project_root)
        self.symbolic_timeout_s = symbolic_timeout_s
        self.fuzz_runs = fuzz_runs

    # ------------------------------------------------------------------ entry point
    def verify(self, mode: EquivalenceMode, harness_path: Path,
               policy: ComparisonPolicy,
               original_bytecode: str | None = None,
               patched_bytecode: str | None = None,
               symbolic_eligible: bool = False,
               static: TierResult | None = None) -> EquivalenceReport:
        report = EquivalenceReport(mode=mode)
        # Tier 1 ran before this was called -- it gates whether a patch is worth fuzzing
        # at all -- so it is handed in rather than recomputed.
        if static is not None:
            report.tiers.append(static)

        # ---- T2: differential fuzzing (always attempted; the workhorse) -------------
        t2 = self._fuzz(harness_path, mode, policy)
        report.tiers.append(t2)
        if t2.outcome is Outcome.VIOLATED:
            report.locked_out = bool((t2.counterexample or {}).get("locked_out"))
            return report
        report.benign_equivalent = t2.outcome is Outcome.HOLDS
        if mode is EquivalenceMode.CONDITIONAL:
            report.adversarial_divergent = bool(
                (t2.counterexample or {}).get("adversarial_divergence")
            )
            report.adversarial_blind = bool(
                (t2.counterexample or {}).get("adversarial_blind")
            )

        # ---- T3: symbolic, only when the function is inside the budget -------------
        if symbolic_eligible:
            t3 = (self._symbolic(original_bytecode, patched_bytecode)
                  if original_bytecode and patched_bytecode
                  else self._symbolic_halmos(harness_path))
            report.tiers.append(t3)
            if t3.outcome is Outcome.VIOLATED:
                report.benign_equivalent = False
            elif t3.outcome is Outcome.HOLDS and mode is EquivalenceMode.STRICT:
                # Proof over the whole domain supersedes the sampled result.
                report.benign_equivalent = True
        return report

    # ------------------------------------------------------------------ tiers
    def _fuzz(self, harness_path: Path, mode: EquivalenceMode,
              policy: ComparisonPolicy) -> TierResult:
        """Run the generated differential harness under Foundry's fuzzer.

        The harness (see harness_gen.py) exposes two families of test functions:
          testDiff_*      benign actor  -> asserts identical observable behaviour
          testAdv_*       malicious actor -> asserts the ORIGINAL is exploitable and
                          the PATCHED is not; only emitted in CONDITIONAL mode
        """
        import time
        t0 = time.time()
        # `policy` is not passed here. It shaped the assertions when the harness was
        # generated, which is where a comparison policy can actually take effect; it was
        # previously also serialised into `SOLSMITH_COMPARE_POLICY` for this subprocess,
        # where nothing read it.
        argv = [CONFIG.tools.forge, "test", "--match-path", str(harness_path),
                "--fuzz-runs", str(self.fuzz_runs), *fuzz_seed_args(), "--json"]
        # Output that is not JSON is forge failing to report, not the patch failing a
        # test. Under four corpus workers a forge process occasionally dies mid-run; in the
        # October re-measurement one such round was filed inconclusive and the whole arm
        # had to be re-run by hand. Retried once, as `ForgeRunner.test` already is, and
        # only then reported inconclusive.
        results = None
        for _attempt in range(2):
            proc = subprocess.run(argv, cwd=self.root, capture_output=True, check=False,
                                  text=True, timeout=1800)
            try:
                results = json.loads(proc.stdout)
                break
            except json.JSONDecodeError:
                continue
        elapsed = time.time() - t0
        if results is None:
            return TierResult(Tier.T2_FUZZ, Outcome.INCONCLUSIVE,
                              detail=(proc.stderr or proc.stdout)[-2000:], elapsed_s=elapsed)

        benign_ok, adv_seen, ce = True, False, None
        adv_blind = adv_reached = locked_out = False
        for payload in results.values():
            for name, r in payload.get("test_results", {}).items():
                ok = r.get("status") == "Success"
                if name.startswith("testDiff") and not ok:
                    benign_ok = False
                    # Any lock-out, not whichever failure happened to be read last:
                    # the counterexample below is one test, the label is about all.
                    locked_out = locked_out or name.startswith("testDiffLockout")
                    ce = {"test": name, "reason": r.get("reason"),
                          "counterexample": r.get("counterexample")}
                if name.startswith("testAdv"):
                    if ok:
                        adv_seen = True
                    # Which assertion failed decides what was learned, and the two are
                    # opposite. "original was not exploitable" means the actor could not
                    # reach the bug, so the round is *undecided* -- it says nothing about
                    # the repair. "patched contract remains exploitable" means the actor
                    # did reach it and the repair failed to close it. Reporting both as
                    # "exploit not closed" attributes actor blindness to repairs, and on
                    # this corpus that is 116 rejections wearing the wrong label.
                    elif "not exploitable" in (r.get("reason") or ""):
                        adv_blind = True
                    else:
                        # "patched contract remains exploitable" -- this actor got past
                        # the first assertion, so the original *was* robbed. That is a
                        # refutation of the repair, not silence about it.
                        adv_reached = True

        if not benign_ok:
            return TierResult(Tier.T2_FUZZ, Outcome.VIOLATED,
                              detail=("honest caller locked out" if locked_out
                                      else "benign-domain divergence"),
                              counterexample={**(ce or {}), "locked_out": locked_out},
                              elapsed_s=elapsed)
        return TierResult(
            Tier.T2_FUZZ, Outcome.HOLDS,
            detail=f"{self.fuzz_runs} runs, no benign divergence",
            # One actor's blind spot is not the round's. With several actors a harness
            # routinely has one that cannot reach this contract's bug and one that can,
            # and reporting the round undecided because *some* actor was blind buries a
            # real refutation: on `Reentrancy_insecure` actor 1 robbed the original and
            # the patch failed to stop it, which is a verdict about the repair.
            counterexample={"adversarial_divergence": adv_seen,
                            "adversarial_blind": adv_blind and not adv_reached}
            if mode is EquivalenceMode.CONDITIONAL else None,
            elapsed_s=elapsed,
        )

    def _symbolic_halmos(self, harness_path: Path) -> TierResult:
        """Tier 3 via halmos, running the harness's `check_*` functions symbolically.

        This replaces the bytecode-equivalence framing the module was first written
        around. Two reasons it is the better fit:

          * It proves the *same obligation the fuzzer samples* -- the very functions the
            T2 run just exercised, on the same deployed pair -- so a T3 pass strictly
            strengthens T2 rather than answering a differently-shaped question.
          * Bytecode equivalence over two whole runtime blobs conflates constructor
            layout, immutables and storage packing with the behaviour under test, and
            times out on almost anything with storage.

        A halmos PASS is a proof over the whole input domain of that function, not a
        sample of it. Failure to *conclude* stays INCONCLUSIVE: unsupported opcodes and
        solver timeouts are routine, and treating them as counterexamples would silently
        reject correct patches.
        """
        import time
        t0 = time.time()
        try:
            proc = subprocess.run(
                # `.stem` leaves the `.t` of `Foo.t.sol`, and halmos matches on the
                # *contract* name -- so it would silently find no tests to run.
                [CONFIG.tools.halmos,
                 "--match-contract", harness_path.name.split(".")[0],
                 "--solver-timeout-assertion", str(self.symbolic_timeout_s * 1000)],
                cwd=self.root, capture_output=True, check=False, text=True,
                timeout=self.symbolic_timeout_s * 4,
            )
        except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
            return TierResult(Tier.T3_SYMBOLIC, Outcome.INCONCLUSIVE,
                              detail=f"{type(exc).__name__}", elapsed_s=time.time() - t0)

        out = proc.stdout + proc.stderr
        elapsed = time.time() - t0
        # halmos prints a per-function verdict and a trailing summary line:
        #   Symbolic test result: N passed; M failed; time: ...
        m = re.search(r"Symbolic test result:\s*(\d+)\s*passed;\s*(\d+)\s*failed", out)
        if not m:
            return TierResult(Tier.T3_SYMBOLIC, Outcome.INCONCLUSIVE,
                              detail=out[-1000:], elapsed_s=elapsed)
        passed, failed = int(m.group(1)), int(m.group(2))
        if failed:
            ce = re.search(r"Counterexample:\s*\n(.*?)\n", out, re.DOTALL)
            return TierResult(Tier.T3_SYMBOLIC, Outcome.VIOLATED,
                              detail=f"{failed} symbolic obligation(s) refuted",
                              counterexample={"halmos": ce.group(1).strip()} if ce else None,
                              elapsed_s=elapsed)
        if passed:
            return TierResult(Tier.T3_SYMBOLIC, Outcome.HOLDS,
                              detail=f"{passed} obligation(s) proved over the whole domain",
                              elapsed_s=elapsed)
        return TierResult(Tier.T3_SYMBOLIC, Outcome.INCONCLUSIVE,
                          detail="no symbolic obligations found", elapsed_s=elapsed)

    def _symbolic(self, code_a: str, code_b: str) -> TierResult:
        """Bounded symbolic equivalence of two runtime bytecode blobs.

        Verify the installed hevm build's flag surface before relying on this; the
        equivalence subcommand's interface has moved between releases. Timeouts are
        expected on anything with unbounded loops or heavy storage -- hence
        INCONCLUSIVE rather than VIOLATED, and hence T2 running unconditionally.
        """
        import time
        t0 = time.time()
        try:
            proc = subprocess.run(
                [CONFIG.tools.hevm, "equivalence",
                 "--code-a", code_a, "--code-b", code_b,
                 "--solver", "z3"],
                capture_output=True, check=False, text=True, timeout=self.symbolic_timeout_s,
            )
        except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
            return TierResult(Tier.T3_SYMBOLIC, Outcome.INCONCLUSIVE,
                              detail=f"{type(exc).__name__}", elapsed_s=time.time() - t0)
        out = (proc.stdout + proc.stderr).lower()
        elapsed = time.time() - t0
        if "not equivalent" in out or "counterexample" in out:
            return TierResult(Tier.T3_SYMBOLIC, Outcome.VIOLATED,
                              detail=proc.stdout[-2000:], elapsed_s=elapsed)
        if "equivalent" in out:
            return TierResult(Tier.T3_SYMBOLIC, Outcome.HOLDS,
                              detail="symbolically equivalent", elapsed_s=elapsed)
        return TierResult(Tier.T3_SYMBOLIC, Outcome.INCONCLUSIVE,
                          detail=out[-1000:], elapsed_s=elapsed)


def symbolic_eligible(facts) -> bool:
    """Cheap admission test for T3, keeping the budget where proofs are reachable."""
    return (not facts.has_loop
            and facts.n_external_calls == 0
            and len(facts.repeated_state_reads) <= 4)
