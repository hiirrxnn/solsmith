"""End-to-end optimisation of a single user-supplied contract.

    solsmith optimise MyToken.sol -o MyToken.optimised.sol

This is the whole system pointed at the case it was built for: a contract arrives with
no project, no tests and no history, and has to come back optimised *and* demonstrably
unbroken.

    1. scaffold      build a throwaway Foundry project around the contract
    2. analyse       Slither -> FunctionFacts, per function
    3. retrieve      pattern layer (what is applicable and safe here) and code layer
                     (exemplars from the corpus KG, ranked by measured evidence and reuse)
    4. plan          resolve cross-family conflicts, pick the equivalence mode
    5. patch         LLM, given the plan and the retrieved references
    6. verify        compile, then run the *original* against the *patched* under the
                     synthesised differential harness, escalating T2 -> T3
    7. measure       forge snapshot on both, accept only if gas actually fell
    8. emit          the patched contract, plus a report of what changed and what was proved

The correctness relation is per patch type: gas rewrites owe STRICT equivalence, security
repairs owe CONDITIONAL -- identical on benign inputs, provably different on the exploit.
A round that fails its relation is rejected and the source reverts, so the file that comes
out has never had an unverified change applied to it.

That guarantee is exactly what the `no_outer_loop` ablation removes, and it is why no
`--ablation` flag is exposed on `solsmith optimise`. The arms exist to be *measured*, by
`scripts/run_ablation.py`, which reads the report rather than writing a contract to disk.
A user-facing flag that emits a file carrying a change the verifier refused would
contradict the sentence above, and someone would eventually pass it.
"""
from __future__ import annotations

import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from .agents.patcher import (
    DeterministicPatcher,
    PatcherAgent,
    RawLLMPatcher,
    SelfRefinePatcher,
)
from .config import CONFIG
from .eval.ablation import FULL, Ablation
from .eval.ablation import get as get_ablation
from .kg.corpus import clone_id
from .kg.facts import extract_facts
from .kg.patterns import load_patterns, load_preconditions
from .kg.priors import PriorSet
from .kg.schema import EquivalenceMode, PatternFamily
from .kg.store import failure_context
from .measure.gas import feed_evidence, measure_delta
from .paths import ESS_PRIORS
from .retrieval.constraints import FunctionFacts
from .retrieval.planner import PatchPlanner
from .retrieval.retriever import ConstrainedRetriever, RetrievalResult
from .scaffold import make_project
from .verify import harness_gen
from .verify.equivalence import (
    ComparisonPolicy,
    EquivalenceVerifier,
    static_tier,
    symbolic_eligible,
    undeployable,
)
from .verify.forge import ForgeRunner
from .verify.slither_delta import (
    SLITHER_SAMPLES,
    SlitherUnavailable,
    run_slither,
    sampled_delta,
)


@dataclass
class RoundOutcome:
    function: str
    patterns: list[str]
    mode: str
    accepted: bool
    reason: str = ""
    runtime_delta: int | None = None
    deploy_delta: int | None = None
    tier: str | None = None
    adversarial_divergent: bool | None = None
    # What the FULL oracle says about this round, regardless of what this arm did with
    # it: "upheld", "refuted", "undecided", or None if verification never ran. On
    # `no_outer_loop` this is the whole measurement -- that arm accepts patches the
    # oracle refutes, and the interesting quantity is how many.
    #
    # Three values rather than a bool, because a harness that will not compile and a
    # patch that demonstrably breaks honest behaviour are both "not verified" and only
    # one of them is a finding. Counting infrastructure failures as refutations would
    # inflate the headline number of the arm that exists to produce it.
    oracle_verdict: str | None = None
    # True when the planner selected two patterns the graph joins with CONFLICTS_WITH.
    # Impossible under the full system by construction, so it is the `no_planner` arm's
    # direct evidence: the mechanism firing, not a worse funnel from which a mechanism is
    # inferred. RQ2 shows one such pair ships a broken contract; this counts how often a
    # planner-free system would select one at corpus scale.
    conflict_ignored: bool = False
    # The LLM returned one function rather than the file, and it was spliced into place
    # (see `patcher._splice_fragment`). Counted so a corpus arm reports how many rounds
    # the splice recovered instead of leaving it to be inferred.
    spliced: bool = False
    # Why the oracle refused, in a sentence (`EquivalenceReport.explain`). `reason` stays
    # the key the corpus report buckets on.
    explanation: str = ""
    # Patterns the contextual blacklist removed before this round was planned.
    #
    # Recorded because the alternative is an ablation nobody can read. `no_feedback`
    # returned a null twice, and both times the artefact could not say whether the
    # mechanism had fired and changed nothing or had never fired at all -- the exclusions
    # existed only in a `round_start` event, which no corpus artefact keeps. A null with
    # `blacklisted=0` and a null with `blacklisted=37` are different results.
    blacklisted: list[str] = field(default_factory=list)
    # Patterns an open breaker withheld and that were let through anyway -- the periodic
    # trial, or the floor that refuses to leave the candidate set empty.
    #
    # The mirror of `blacklisted`, and recorded for the same reason. A null whose
    # exclusions all cost a candidate and a null whose exclusions were all rescued a line
    # later are opposite findings about the mechanism, and `blacklisted` alone reports
    # them identically. Without this the floor added to stop the cascade would itself be
    # unfalsifiable: an arm could exclude 49 pattern-rounds, rescue all 49, and present
    # as a working blacklist that changed nothing.
    on_trial: list[str] = field(default_factory=list)
    # The subset of `on_trial` the floor rescued rather than the periodic timer trialled.
    # Held apart because a run whose admissions are nearly all floor rescues has a
    # blacklist that excluded every candidate and was caught by its own guard -- the
    # cascade, still happening, merely survived. That is a different finding from a
    # breaker periodically re-testing a context, and one number cannot report both.
    on_trial_floor: list[str] = field(default_factory=list)

    @property
    def unsound(self) -> bool:
        """Accepted by this arm and *conclusively refuted* by the full oracle."""
        return self.accepted and self.oracle_verdict == "refuted"


@dataclass
class OptimiseReport:
    contract: str
    original_source: str
    final_source: str
    rounds: list[RoundOutcome] = field(default_factory=list)
    # Patterns the contextual blacklist excluded, over every retrieval this run made --
    # including retrievals that produced no round at all, which is the destructive case
    # and the one the per-round counter cannot see.
    blacklisted: list[str] = field(default_factory=list)
    # Trial admissions over every retrieval this run made, on the same footing as
    # `blacklisted` above and for the same reason: a retrieval that produced no round
    # still says whether the breaker withheld a pattern or handed one back.
    on_trial: list[str] = field(default_factory=list)
    on_trial_floor: list[str] = field(default_factory=list)
    deploy_before: int | None = None
    deploy_after: int | None = None
    findings_before: int = 0
    findings_after: int = 0
    resolved: list[str] = field(default_factory=list)
    total_runtime_delta: int = 0
    wall_clock_s: float = 0.0
    tokens: int = 0
    # Kept split because prompt and completion tokens are priced differently and a
    # blended total cannot be taken apart again -- which is why RQ6's cost column could
    # not be computed from `tokens` alone.
    prompt_tokens: int = 0
    completion_tokens: int = 0
    ablation: str = "full"
    model: str = ""
    # Things that went wrong without failing the run: an analyser that could not answer,
    # a measurement not taken. Empty on a clean run, and never silently absorbed into a
    # number.
    notes: list[str] = field(default_factory=list)

    @property
    def usd_cost(self) -> float | None:
        """None when the model is unpriced -- never 0.0, which reads as "free"."""
        from .eval.cost import usd_cost
        return usd_cost(self.model, self.prompt_tokens, self.completion_tokens)

    @property
    def changed(self) -> bool:
        return self.final_source.strip() != self.original_source.strip()

    @property
    def accepted_rounds(self) -> list[RoundOutcome]:
        return [r for r in self.rounds if r.accepted]

    @property
    def unsound_rounds(self) -> list[RoundOutcome]:
        """Rounds this arm accepted that the full oracle *refutes*.

        Always empty on the full system, by construction. On `no_outer_loop` it is the
        result: contracts that compile, pass the author's tests and satisfy Slither,
        shipped by a verifier that asks nothing further.
        """
        return [r for r in self.rounds if r.unsound]

    @property
    def unchecked_rounds(self) -> list[RoundOutcome]:
        """Accepted rounds the oracle could not decide either way.

        Reported separately from `unsound_rounds` and never folded into it. These are
        patches nobody has evidence against -- they may well be correct -- and counting
        them as refutations would let a harness that failed to compile masquerade as a
        finding about patch quality. The same distinction cost this project 22
        misfiled rounds once already.
        """
        return [r for r in self.rounds
                if r.accepted and r.oracle_verdict == "undecided"]

    @property
    def verification_broken(self) -> bool:
        """True when rounds reached the verifier and *none* of them concluded anything.

        "No verified improvement found" is a legitimate result and an infrastructure
        failure reads exactly like it. When the generated harness would not compile,
        every round rejected with `tier=NONE`, the command printed that sentence and
        exited 0 -- so the end-to-end suite scored it a pass while the entire
        CONDITIONAL path was dead. A round that was rejected *before* verification (a
        patcher no-op, a compile error in the patch itself) is not evidence either way,
        so those are excluded: the signal is rounds that got as far as asking.
        """
        asked = [r for r in self.rounds
                 if r.reason.startswith("equivalence not established")]
        return bool(asked) and all(r.tier is None for r in asked)

    def summary(self) -> str:
        gas = (f"{self.total_runtime_delta:+d} runtime"
               if self.total_runtime_delta else "no gas change")
        deploy = ("" if self.deploy_before is None or self.deploy_after is None
                  else f", {self.deploy_after - self.deploy_before:+d} deploy")
        return (f"{len(self.accepted_rounds)}/{len(self.rounds)} rounds accepted, "
                f"{gas}{deploy}, findings {self.findings_before}->{self.findings_after}")


def _contract_name(source: str, fallback: str) -> str:
    """The first contract declared, used to name the scaffolded file.

    Only for the *filename*. Which contract the pipeline actually works on is decided by
    `select_target` once Slither can see the file, because the first declaration is
    routinely not the subject.
    """
    import re
    m = re.search(r"^\s*(?:abstract\s+)?contract\s+([A-Za-z_]\w*)", source, re.MULTILINE)
    return m.group(1) if m else fallback


def _contracts_with_findings(findings: list[dict]) -> set[str]:
    """Contracts carrying at least one high or medium Slither finding."""
    out: set[str] = set()
    for f in findings:
        if f.get("impact") not in ("High", "Medium"):
            continue
        for e in f.get("elements", []):
            parent = (e.get("type_specific_fields") or {}).get("parent", {})
            if parent.get("name"):
                out.add(parent["name"])
                break
    return out


def select_target(slither, fallback: str, findings: list[dict] | None = None) -> str:
    """The contract the file is *about*: one with something to repair, then most surface.

    The pipeline used the first `contract` declaration in the file for everything --
    facts, plan, harness, gas probe, measurement. On **19 of the 143** SmartBugs files
    that is not the subject, and the misses are not marginal:

        0x627fa62c...  analysed `Ownable`     instead of `TokenBank`
        smart_billions analysed `ERC20Basic`  instead of `SmartBillions`
        BECToken       analysed `ERC20Basic`  instead of `PausableToken`

    `Ownable` is a three-function ownership mixin and `ERC20Basic` is an abstract
    interface with no bodies at all, so those rounds could only ever no-op -- and the
    funnel recorded them as the patcher having no rule, which is a claim about the
    patcher standing in for a contract that was never examined.

    Entrypoint count alone -- the rule `scripts/validate_attackers.py` uses -- fixes those
    three and breaks a fourth shape. `modifier_reentrancy.sol` ships the victim beside an
    `attack` PoC, and the PoC has the larger surface, so counting entrypoints selects the
    attacker. Slither's own findings settle it: the high/medium findings land on
    `ModifierEntrancy`, not on `attack`.

    Neither signal is sufficient alone. On `0x627fa62c` the findings are spread across
    `TokenBank` (1) and `Token` (2), so *most findings* picks the token; on
    `modifier_reentrancy` *most entrypoints* picks the attacker. Ranked together --
    has-a-finding first, entrypoint count second -- all four resolve correctly. The rule
    reads as what it is: repair a contract that has something to repair, and among those
    the one with the most surface.

    Findings are optional so the selector still works before Slither has run, and so
    `solsmith analyse` can call it.
    """
    from .verify import harness_gen

    flagged = _contracts_with_findings(findings or [])
    # Libraries are excluded alongside interfaces. A library has no storage and is not
    # the subject of a vulnerability report, but Slither's `is_interface` is False for
    # one -- so `spank_chain_payment.sol` selected `ECTools`, a signature-recovery
    # library, over `LedgerChannel`, which is the contract the SpankChain hack was about.
    ranked = [(1 if c.name in flagged else 0, len(harness_gen.entrypoints(c)), c.name)
              for c in slither.contracts
              if not c.is_interface and not getattr(c, "is_library", False)]
    ranked = [r for r in ranked if r[1]]          # no entrypoints, nothing to repair through
    if not ranked:
        return fallback
    # `max` is stable, so ties go to the first declaration and a file whose subject
    # genuinely is first keeps behaving exactly as before.
    return max(ranked, key=lambda t: (t[0], t[1]))[2]


# RQ4a's two baselines are patchers, not ablation arms, and that is the point: they vary
# how the patch is produced and leave every measurement downstream identical -- same
# target, same harness, same tiered oracle, same funnel. Scoring a baseline differently
# from the system it is a baseline for confounds the comparison.
#
# Looked up strictly. This was `.get(patcher_kind, PatcherAgent)`, so an unknown name --
# a typo of "deterministic" -- silently became the *LLM* patcher: an arm labelled one
# thing, measured as another, and billed to an API key.
PATCHERS = {
    "deterministic": DeterministicPatcher,
    "llm": PatcherAgent,
    "raw_llm": RawLLMPatcher,
    "self_refine": SelfRefinePatcher,
}


def optimise(source_path: Path | str, patcher_kind: str = "llm",
             alpha: float = 0.5, beta: float = 0.5, solc: str | None = None,
             index_path: Path | str | None = None,
             priors_path: Path | str = ESS_PRIORS,
             store=None, keep_workdir: Path | None = None,
             verbose: bool = False, on_event=None,
             ablation: Ablation | str = FULL) -> OptimiseReport:
    """Optimise one contract file. Returns a report; does not modify the input.

    `on_event(dict)` is called as each stage completes. A full run takes tens of seconds
    -- scaffolding, a baseline measure, then a compile plus a fuzz campaign per round --
    and a caller with no visibility into that can only show a spinner.

    `ablation` disables exactly one mechanism for RQ4 (see `eval/ablation.py`). The
    equivalence check runs in every arm including `no_outer_loop`, which simply does not
    let it decide -- so `RoundOutcome.oracle_verdict` records what the full criterion
    would have said and the arm's unsound acceptances can be counted rather than assumed.
    """
    if patcher_kind not in PATCHERS:
        # Before any Slither or Foundry work, so a typo costs nothing.
        raise ValueError(f"unknown patcher {patcher_kind!r}; expected one of "
                         f"{', '.join(sorted(PATCHERS))}")
    # One readable error naming the missing tool, instead of `FileNotFoundError: 'forge'`
    # from inside `subprocess` several frames below anything that says "Foundry".
    from .doctor import require_toolchain
    require_toolchain()
    ab = get_ablation(ablation) if isinstance(ablation, str) else ablation
    def emit(**payload):
        if on_event is not None:
            on_event(payload)
    t0 = time.time()
    source_path = Path(source_path)
    # `utf-8-sig`, not the default. An editor on Windows saves a byte-order mark, solc
    # reads it as the first token, and the run ended on "ParserError: Expected pragma"
    # pointing at a line that visibly begins with `pragma`.
    original = source_path.read_text(encoding="utf-8-sig")
    # Names the scaffolded file; the contract actually worked on is chosen below, once
    # Slither can see it. The two differ on 19 of the 143 SmartBugs files.
    file_stem = _contract_name(original, source_path.stem)
    contract = file_stem

    report = OptimiseReport(
        contract=contract, original_source=original, final_source=original,
        ablation=ab.name,
        # The deterministic arm spends nothing, and recording "" for it is what lets
        # `usd_cost` distinguish a free run from an unpriced one.
        model="" if patcher_kind == "deterministic" else CONFIG.llm.model)

    code_index = None
    if ab.code_rag and index_path and Path(index_path).exists():
        from .retrieval.rag import CodeIndex
        code_index = CodeIndex.load(index_path)
        # Without the sidecar the pattern-aware stage has nothing to rank by and the
        # order is the paper's -- correct, and invisible unless it is said.
        if ab.exemplar_properties and code_index.lacks is None:
            report.notes.append(
                f"no exemplar properties beside the index at {index_path}: exemplars "
                f"are ranked by similarity and trust alone (write them with "
                f"`scripts/kg_extend.py sidecar`)")
    elif ab.code_rag and index_path:
        report.notes.append(f"no code index at {index_path}: code retrieval is off for "
                            f"this run (build one with `solsmith index`)")

    # Without a graph the ESS priors are the *only* gas evidence, and an empty PriorSet
    # scores every gas pattern zero -- the planner then picks repairs at every alpha and
    # the gas/security trade-off is gone. That used to happen silently whenever the
    # process started outside the checkout; it is now a note on the report.
    if store is None and not Path(priors_path).exists():
        report.notes.append(f"no ESS priors at {priors_path} and no graph: every gas "
                            f"pattern scores 0, so alpha cannot trade gas against security")

    patcher = PATCHERS[patcher_kind]()
    retriever = ConstrainedRetriever(store, load_patterns(), load_preconditions(),
                                     priors=PriorSet.load(priors_path),
                                     safety_edges=ab.safety_edges,
                                     constraints=ab.constraints)
    planner = PatchPlanner(alpha=alpha, beta=beta, conflict_aware=ab.planner)

    emit(stage="scaffold", contract=contract)
    work_root = Path(tempfile.mkdtemp(prefix="solsmith-opt-"))
    work = work_root / "project"
    try:
        make_project(work, original, f"{file_stem}.sol")
        src = work / "src" / f"{file_stem}.sol"
        forge = ForgeRunner(work, contract_source=Path("src") / f"{file_stem}.sol")
        verifier = EquivalenceVerifier(work)

        compiled, errors = forge.build()
        if not compiled:
            raise RuntimeError(f"input contract does not compile: {errors[:1]}")

        # Now that the file compiles, pick the contract the file is actually about. A
        # failure here is not fatal: the first declaration is a worse target but a valid
        # one, and losing the contract entirely would be worse than analysing the wrong
        # half of it.
        # Findings come first now: they decide *which* contract is worked on, and they
        # do not depend on the answer. Running them here rather than after the baseline
        # measurement costs nothing -- the same call was made either way.
        baseline_findings = run_slither(src, solc)
        baseline_samples = [baseline_findings, *(run_slither(src, solc)
                                                 for _ in range(SLITHER_SAMPLES - 1))]

        analysis = None
        try:
            from slither import Slither

            analysis = Slither(str(src), **({"solc": solc} if solc else {}))
            contract = select_target(analysis, file_stem, baseline_findings)
        except Exception as exc:                                  # noqa: BLE001
            report.notes.append(f"target selection fell back to {file_stem}: {exc}")
        # Said here, or it surfaces as `forge inspect` failing to find an artefact.
        if analysis is not None and not any(c.name == contract and not c.is_interface
                                            for c in analysis.contracts):
            raise RuntimeError("nothing to optimise: the source declares no contract "
                               "with code")
        # Has code, cannot be deployed. Unsaid, it surfaced three stages later as "the
        # generated gas probe failed to build: Cannot instantiate an abstract contract",
        # which names our scaffolding rather than the reader's input.
        if analysis is not None and any(c.name == contract and getattr(c, "is_abstract", False)
                                        for c in analysis.contracts):
            raise RuntimeError(f"nothing to optimise: {contract} is abstract, so it cannot "
                               f"be deployed and nothing about it can be measured -- give "
                               f"the concrete contract that inherits from it")
        report.contract = contract
        emit(stage="target", contract=contract, file=file_stem)

        # Synthetic gas benchmark, written once and never regenerated, so before/after
        # holds the benchmark fixed and varies only the contract. Without it a contract
        # that arrives without tests has no runtime gas column at all.
        # Reuses the analysis above rather than building a fourth Slither for the same
        # unpatched file. Both look at the same bytes at the same point in the run.
        _write_gas_probe(work, contract, solc, analysis)

        baseline = forge.measure(contract)
        # The unpatched project must build, gas probe included, before any round runs.
        # Every round's build compiles the probe too, so a probe that does not compile
        # fails every round -- and each failure is filed as "patched contract does not
        # compile", blaming patches for our own generated file, and recorded against the
        # plan's patterns in the graph. That happened on 2026-10-04: once `build` read
        # compile errors from forge's JSON, the baseline stopped raising, and two
        # contracts whose probes do not compile (`spank_chain_payment`, linked-library
        # placeholders; `arbitrary_location_write_simple`, a uint-to-address cast) ran 19
        # rounds of false blame. Spank_chain's failures pushed `vuln.cei_reorder` over the
        # blacklist threshold and cost the feedback sweep 9 repairs it should not have.
        if not baseline.compiled:
            # "failed to build", never "does not compile": the corpus runner reads the
            # latter as the *contract* not compiling -- a corpus property, funnel stage
            # `parsed` -- and the original already built above. What failed is ours.
            raise RuntimeError(
                f"baseline measurement failed: the generated gas probe failed to build: "
                f"{(baseline.compile_errors or ['?'])[0][:300]}")
        report.deploy_before = baseline.deploy_gas
        report.findings_before = len(baseline_findings)
        emit(stage="baseline", deploy_gas=baseline.deploy_gas,
             findings=len(baseline_findings),
             detectors=sorted({f.get("check") for f in baseline_findings if f.get("check")}))

        extraction = extract_facts(str(src), solc)
        emit(stage="analysed",
             functions=sorted(extraction.for_contract(contract)))
        latest = baseline

        # One round per function, then one for the contract as a whole.
        #
        # `retrieve_contract` had no caller in this pipeline, only in `solsmith analyse`.
        # Three of the sixteen patterns are CONTRACT-scoped -- `gas.immutable_or_constant`,
        # `gas.struct_packing`, `gas.bitmap_role_packing` -- so a fifth of the library, and
        # the whole declaration-rewriting family, could never be proposed by an experiment.
        # It also made the ENABLES edge the README leads with structurally unreachable:
        # `vuln.access_control_modifier` enables `gas.bitmap_role_packing`, the planner's
        # synergy bonus applies only to enabled patterns that are *also selected*, and a
        # contract-scoped pattern was never a candidate to select.
        #
        # Retrieved once, not once per function: a declaration-level rewrite proposed per
        # function would be proposed as many times as the contract has functions, which is
        # the reason the two entry points exist.
        fn_facts = extraction.for_contract(contract)
        rounds: list[tuple[str, FunctionFacts, RetrievalResult]] = [
            (key, facts, retriever.retrieve(facts)) for key, facts in fn_facts.items()
        ]
        if fn_facts:
            contract_retrieval = retriever.retrieve_contract(fn_facts)
            if contract_retrieval.facts is not None:
                rounds.append((f"{contract} <contract scope>",
                               contract_retrieval.facts, contract_retrieval))

        # Collected from every retrieval, not from the rounds that survive it. The
        # round-level counter below misses the case that matters: when the blacklist
        # excludes every candidate, `plan.patches` is empty, the loop `continue`s, and
        # no `RoundOutcome` is ever created -- so a contract the mechanism shut out
        # entirely reported `blacklisted=0`. In the measurement that exposed this, 29 of
        # 31 contracts produced zero rounds and the artefact recorded 7 exclusions.
        report.blacklisted.extend(
            pid for _k, _f, r in rounds
            for pid, why in r.excluded.items()
            if why.startswith("contextually blacklisted"))
        report.on_trial.extend(
            pid for _k, _f, r in rounds for pid in r.admitted)
        report.on_trial_floor.extend(
            pid for _k, _f, r in rounds
            for pid, kind in r.trial_kind.items() if kind == "floor")

        # A work queue rather than a loop over `rounds`, so a rejected mixed round can be
        # followed by its gas rewrites alone (`_gas_only`).
        queue = [(key, facts, retrieval, None) for key, facts, retrieval in rounds]
        while queue:
            key, facts, retrieval, forced = queue.pop(0)
            plan = forced if forced is not None else planner.plan(retrieval)
            if not plan.patches:
                continue

            before_source = src.read_text()
            outcome = RoundOutcome(
                function=key, patterns=list(plan.pattern_ids),
                mode=plan.equivalence_mode.value, accepted=False,
                conflict_ignored=any(n.startswith("CONFLICT IGNORED")
                                     for n in plan.notes),
                blacklisted=sorted(pid for pid, why in retrieval.excluded.items()
                                   if why.startswith("contextually blacklisted")),
                on_trial=sorted(retrieval.admitted),
                on_trial_floor=sorted(p for p, k in retrieval.trial_kind.items()
                                      if k == "floor"))
            emit(stage="round_start", function=key, patterns=list(plan.pattern_ids),
                 mode=plan.equivalence_mode.value,
                 excluded=dict(retrieval.excluded))

            # ---- code-layer references: the RAG half ------------------------------
            references = []
            if code_index is not None:
                # Slither's span first: see `_declared_source` for what the regex slice
                # got wrong. The slice stays as the fallback for a run where Slither
                # could not load the file, and a miss of both is the whole file, as
                # before -- which is also what a contract-scope round asks with.
                fn_src = (_declared_source(analysis, key)
                          or _function_source(before_source, key))
                # `store` traverses the code layer for each kept reference, so the
                # prompt carries the exemplar's guards and state declarations rather
                # than a bare body.
                references = code_index.search(
                    fn_src or before_source, facts.signature, store=store,
                    # The function's own clone group: itself, when the file is in the
                    # corpus (all 143 SmartBugs files are), and its renamed copies.
                    exclude_clones=[clone_id(fn_src)] if fn_src else (),
                    properties=(_wanted_properties(plan, facts)
                                if ab.exemplar_properties else ()),
                    calls_out=(facts.n_external_calls > 0
                               if ab.exemplar_properties else None))
                emit(stage="retrieved", function=key, references=[
                    {"contract": r.doc.contract, "signature": r.doc.signature,
                     "trust": r.trust, "guf": r.doc.guf, "label": r.doc.label,
                     "file": r.doc.file, "source": r.doc.source[:1200],
                     "standing": r.standing}
                    for r in references])

            result = patcher.apply(plan, facts, before_source, contract,
                                   facts.holds_properties, references=references)
            blamed = _attribution(plan.pattern_ids, result.applied)
            report.prompt_tokens += result.prompt_tokens
            report.completion_tokens += result.completion_tokens
            report.tokens += result.prompt_tokens + result.completion_tokens
            outcome.spliced = result.spliced

            if result.source.strip() == before_source.strip():
                outcome.reason = "patcher returned the source unchanged"
                # The reason string is deliberately unchanged: it is the key the corpus
                # artefact counts as `patcher no-op` and the tables read by name. What
                # was missing is *which* no-op this is. `_result` distinguishes a
                # truncated response from one holding no complete source, and then that
                # diagnostic died here, because this branch reads only `result.source`.
                #
                # So the artefact could not separate "the model declined to change
                # anything" from "we could not use what it said" -- 128 rounds in one
                # bucket, the largest rejection cause in the arm the thesis compares
                # against the rule library. Routed to `report.notes`, which the corpus
                # runner already prints loudly under "reported a measurement that could
                # not be determined", because that is exactly what this is.
                if result.unusable:
                    report.notes.append(
                        f"{contract}.{outcome.function}: {result.unusable}")
                # No failure is recorded: nothing was tried, so nothing was learned about
                # the pattern. Counting a no-op as a failure taught the graph that the
                # rule library has no rule for a shape -- a fact about the patcher -- and
                # read it as the pattern failing in this context.
                report.rounds.append(outcome)
                # This branch `continue`s past the emit below, so a vacuous round used
                # to report a start and never a finish -- a caller tracking progress
                # waits on it forever.
                emit(stage="round_done", **outcome.__dict__)
                continue

            src.write_text(result.source)
            try:
                after = forge.measure(contract, stop_on_failure=True)
                if not after.compiled:
                    outcome.reason = f"patched contract does not compile: {after.compile_errors[:1]}"
                    raise _Reject
                if after.failures:
                    outcome.reason = f"tests regressed: {after.failures[0].get('test')}"
                    raise _Reject

                # A raise here rejects the round. The alternative -- treating "slither
                # could not tell" as "slither found nothing" -- reports every baseline
                # finding as resolved by this patch.
                try:
                    delta_sec = sampled_delta(baseline_samples, src, solc,
                                              run_slither(src, solc))
                except SlitherUnavailable as exc:
                    outcome.reason = f"security analysis failed on the patch: {exc}"
                    raise _Reject from exc
                t1 = static_tier(delta_sec)
                if delta_sec.has_regression:
                    outcome.reason = f"introduced a finding: {delta_sec.summary()}"
                    # Tier 1 refuted this, and saying so is the difference between "the
                    # static tier caught it" and "nothing concluded" -- which were the
                    # same `None` before.
                    outcome.tier = t1.tier.value
                    raise _Reject

                eq = _verify(verifier, work, contract, plan, before_source,
                             result.source, baseline_findings, facts, solc,
                             drain_hint=facts.signature.split(".")[-1],
                             keep=bool(keep_workdir), symbolic=ab.symbolic,
                             static=t1)
                outcome.tier = (eq.strongest_conclusive.value
                                if eq.strongest_conclusive else None)
                outcome.adversarial_divergent = eq.adversarial_divergent
                outcome.oracle_verdict = eq.verdict
                # `no_outer_loop` reproduces what prior work guarantees: it has already
                # required a clean compile, the author's tests and no new Slither finding,
                # and it asks nothing further. The verdict above is still recorded, which
                # is the entire point of running that arm -- an ablation that merely
                # accepted more would show a bigger funnel and prove nothing.
                if ab.outer_loop and not eq.verified:
                    outcome.reason = f"equivalence not established: {eq.summary()}"
                    outcome.explanation = eq.explain()
                    raise _Reject

                gas = measure_delta(latest, after)
                outcome.runtime_delta = gas.runtime_delta
                outcome.deploy_delta = gas.deploy_delta
                # A repair is allowed to cost gas; an optimization is not.
                if plan.equivalence_mode is EquivalenceMode.STRICT and not gas.improved:
                    outcome.reason = f"no gas improvement: {gas.summary()}"
                    raise _Reject

                outcome.accepted = True
                # An arm that skipped the equivalence gate must not label its output
                # "verified": that word is the whole claim, and applying it to a patch
                # nothing checked is how the ablation would end up quoted as a result.
                outcome.reason = ("verified" if ab.outer_loop
                                  else f"accepted without equivalence "
                                       f"(oracle: {eq.verdict})")
                report.total_runtime_delta += gas.total_delta
                latest = after
                # This context is not wrong for these patterns after all; let them back.
                _record_success(store, ab, plan.pattern_ids, retrieval)

                # Close the loop: an accepted round *is* an `Instance`. It has a
                # measured before/after gas delta, an equivalence verdict with the tier
                # that produced it, and the compiler version it was measured under --
                # exactly the evidence the ESS priors are estimated from.
                #
                # Until now the graph only learned from failure. `record_failure` wrote
                # `FAILED_IN` on every rejection while `feed_evidence` was called from
                # one calibration script and never from the pipeline, so after any
                # number of successful runs the graph still held the single `Instance`
                # that calibration had put there. A system described as self-improving
                # was improving in one direction only.
                # Gated on the oracle rather than on `outcome.accepted`: under
                # `no_outer_loop` an accepted round may be one the verifier refutes, and
                # writing its gas delta as evidence would let an ablation arm poison the
                # priors the full system reads.
                if store is not None and eq.verdict == "upheld":
                    feed_evidence(
                        store, plan.pattern_ids, gas,
                        code_before=before_source, code_after=result.source,
                        # The *detected* version, not the `--solc` argument. That
                        # argument is usually absent -- the compiler is chosen from the
                        # pragma -- and recording "" makes the observation permanently
                        # unmatchable, so the version weighting that is the whole point
                        # of storing a version can never fire on it.
                        solc=extraction.solc_version or solc or "",
                        equivalence_verified=True,
                        equivalence_tier=outcome.tier,
                        source_repo=str(source_path),
                    )
            except RuntimeError as exc:
                # A measurement that cannot be taken on *this patch* rejects the round,
                # not the contract. `_inspect_creation_cost` raises when `forge inspect`
                # exits non-zero on the patched source, and nothing caught it, so the
                # exception left `optimise` entirely and the corpus runner filed the
                # whole contract as a crash -- discarding the rounds that had already
                # succeeded and the baseline it had already measured.
                #
                # Latent until the inheritance fix, which is the point. That change gave
                # these contracts more rounds, and one of the new ones produced a patch
                # forge would not inspect; two contracts that had reached `planned` in
                # every previous run became `compiled` with a RuntimeError. A per-round
                # failure that can destroy a contract's whole result is a fragility
                # whatever surfaces it.
                outcome.reason = f"measurement failed on the patch: {exc}"[:300]
                src.write_text(before_source)
                forge.build()
                _record_failure(store, ab, blamed, retrieval, outcome.reason)
            except _Reject:
                src.write_text(before_source)
                forge.build()
                _record_failure(store, ab, blamed, retrieval, outcome.reason)
            report.rounds.append(outcome)
            emit(stage="round_done", **outcome.__dict__)
            if verbose:
                mark = "accept" if outcome.accepted else "reject"
                print(f"  [{mark}] {key} {outcome.patterns} {outcome.mode} :: {outcome.reason}")
            if forced is None and not outcome.accepted:
                follow_up = (_without_owner_check(plan, outcome.reason, blamed)
                             or _gas_only(plan, outcome.reason, blamed))
                if follow_up is not None:
                    queue.insert(0, (key, facts, retrieval, follow_up))

        report.final_source = src.read_text()
        try:
            final_findings = run_slither(src, solc)
            final_delta = sampled_delta(baseline_samples, src, solc, final_findings)
        except SlitherUnavailable as exc:
            # Not determined, and said so. Carrying the baseline forward keeps
            # `improved_security` false, which is the conservative reading; claiming
            # zero findings would report every one of them as resolved by this run.
            report.findings_after = report.findings_before
            report.resolved = []
            report.notes.append(f"final security analysis failed: {exc}")
        else:
            report.findings_after = len(final_findings)
            # Sorted: the delta is computed over sets, so the order varied run to run and a
            # before/after diff of two identical runs reported a change (2026-11-20).
            report.resolved = sorted(f.get("check", "") for f in final_delta.resolved)
        report.deploy_after = latest.deploy_gas
        if keep_workdir:
            shutil.copytree(work, keep_workdir, dirs_exist_ok=True)
    finally:
        shutil.rmtree(work_root, ignore_errors=True)
        report.wall_clock_s = time.time() - t0
    emit(stage="done", summary=report.summary())
    return report


class _Reject(Exception):
    """Round rejected; the caller reverts the source."""


def _record_failure(store, ab, pattern_ids, retrieval, reason: str) -> None:
    """Attribute a rejected round to its patterns, in the context they were proposed in.

    This pipeline learned in one direction only. `feed_evidence` runs on every accepted
    round, so the graph accumulated successes, while `record_failure` was called from
    exactly one place -- the LangGraph dual loop in `agents/graph.py`, which no
    experiment drives. Every corpus number in docs/EXPERIMENTS.md was therefore produced
    by a system whose contextual blacklist could never fire, and the `no_feedback`
    ablation would have measured a component that was already off.

    A missing store means "do not record", not "crash the round": analysis and the
    deterministic arm both run without a database.
    """
    if store is None or not ab.feedback or not pattern_ids:
        return
    for pid in pattern_ids:
        for cid in _failure_key(retrieval, pid):
            store.record_failure(pid, cid, reason[:120])


def _gas_only(plan, reason: str, applied: list[str] | None = None):
    """The gas half of a rejected mixed plan, as a round of its own -- or None.

    On 0.4.x the overflow guard is proposed for almost every function, so a gas rewrite
    nearly always rides in a CONDITIONAL round with a repair, and when the repair cannot
    be demonstrated the round is rejected with the rewrite in it: the mapping cache was
    never accepted on the corpus. Only a rejection on equivalence grounds is followed up
    -- that verdict was about the repair; a compile failure or a regressed test says
    nothing about which half was at fault, and a follow-up would usually repeat it. The
    gas-only round is STRICT: identical behaviour on every input, and a real saving.
    """
    from dataclasses import replace

    if not reason.startswith("equivalence not established"):
        return None
    gas = [p for p in plan.patches if p.pattern.family is PatternFamily.GAS]
    if not gas or len(gas) == len(plan.patches):
        return None
    # `applied` is what the patcher says it wrote (`_attribution`: exact for the rule
    # library, the whole plan for the model). A gas rewrite that did not apply in the
    # mixed round will not apply alone either, and the follow-up would be a no-op round.
    if applied is not None and not {p.pattern.id for p in gas} & set(applied):
        return None
    follow = replace(plan, patches=gas, notes=[*plan.notes, "gas-only follow-up"])
    follow.equivalence_mode = follow.required_mode()
    return follow


def _without_owner_check(plan, reason: str, applied: list[str] | None = None):
    """A plan the lock-out probe refused, without the owner check it refused -- or None.

    An owner check is proposed for a function that pays out and is refused by the probe
    when honest callers need it, and every other repair in the round went down with it:
    `CryptoRoulette.play` planned one beside the `memory` fix for its uninitialised
    pointer, and the pointer stayed. Only a lock-out is followed up, and only when the
    check was applied, since it is then the check the verdict was about.
    """
    from dataclasses import replace

    check = "vuln.access_control_modifier"
    if "locked_out=True" not in reason or (applied is not None and check not in applied):
        return None
    rest = [p for p in plan.patches if p.pattern.id != check]
    if not rest or len(rest) == len(plan.patches):
        return None
    follow = replace(plan, patches=rest, notes=[*plan.notes, "without the owner check"])
    follow.equivalence_mode = follow.required_mode()
    return follow


def _attribution(planned: list[str], applied: list[str] | None) -> list[str]:
    """The patterns a rejected round is charged to.

    Every planned pattern was charged, including ones the patcher never applied: a plan
    of {cei_reorder, access_control_modifier} on a contract with no owner variable
    applied only the reorder, and a refutation then also counted against access control.
    Where the patcher says what it applied -- the rule library does, exactly -- only those
    are charged. A patcher that cannot say (the LLM rewrites freely) is charged for the
    whole plan, as before.
    """
    chosen = [p for p in planned if p in set(applied or [])]
    return chosen or list(planned)


def _failure_key(retrieval, pattern_id: str) -> list[str]:
    """The key the retriever read this pattern's feedback on -- so write it there.

    Every candidate on both retrieval paths passes through `_apply_blacklist`, which
    records its key, so the lookup is the ordinary case. The fallback is the unscoped key
    and exists only so a pattern planned by some future path that skips retrieval still
    records *something*; `tests/test_failure_key.py` asserts no current path takes it.
    """
    key = getattr(retrieval, "failure_keys", {}).get(pattern_id)
    return key if key is not None else failure_context(retrieval.active_preconditions)


def _record_success(store, ab, pattern_ids, retrieval) -> None:
    """Clear the consecutive-failure streak for patterns that just worked here.

    The mirror of `_record_failure`, and without it the exclusion half of the contextual
    blacklist is a one-way ratchet: the streak only ever grows, so any threshold
    eventually removes a pattern that succeeds most of the time. `vuln.cei_reorder`
    accrues roughly 0.29 failures per contract on this corpus, which would cross a
    threshold of three around the tenth contract and take the principal reentrancy repair
    out of the rest of the class.

    Gated on `ab.feedback` exactly as the failure side is, so `no_feedback` removes the
    whole mechanism rather than half of it -- an arm that suppressed only the writes would
    still be reading streaks the full system had cleared.
    """
    if store is None or not ab.feedback or not pattern_ids:
        return
    for pid in pattern_ids:
        for cid in _failure_key(retrieval, pid):
            store.record_success(pid, cid)


def _function_source(source: str, key: str) -> str | None:
    """Best-effort slice of one function's text, for the RAG query.

    The fallback now, behind `_declared_source`: it needs the closing brace at exactly a
    four-space indent and takes the first function of that name anywhere in the file.
    """
    import re
    name = key.split(".")[-1].split("(")[0]
    m = re.search(rf"(function\s+{re.escape(name)}\s*\(.*?\n    \}})", source, re.DOTALL)
    return m.group(1) if m else None


def _declared_source(analysis, key: str) -> str | None:
    """The exact text of the function a round targets: Slither's span, as the index has it.

    `key` is `<declaring contract>.<full name>` (`FactExtraction.for_contract`), so the
    lookup is by the contract that declares the body -- inherited functions resolve, and
    a name two contracts share cannot pick the wrong one. The text is the same
    `source_mapping.content` the corpus ingest stores as `FunctionDoc.source`, so its
    `clone_id` is the target's own clone group in the index.
    """
    if analysis is None or " " in key:            # "<C> <contract scope>" has no body
        return None
    contract, _, signature = key.partition(".")
    for c in analysis.contracts:
        if c.name != contract:
            continue
        for fn in c.functions_declared:
            if fn.full_name == signature:
                src = getattr(fn.source_mapping, "content", None)
                if src:
                    return src
    return None


def _wanted_properties(plan, facts: FunctionFacts) -> set[str]:
    """What an exemplar for this round should hold: what the plan adds, what the target has.

    Establishing a property is the point of a repair; keeping the others is the point of
    every round, gas rewrites included -- a reentrant exemplar is a bad thing to show a
    model rewriting a function that is not reentrant.
    """
    out = set(facts.holds_properties)
    for sp in plan.patches:
        out.update(sp.pattern.establishes)
    return out


def _write_gas_probe(work: Path, contract: str, solc: str | None, analysis=None) -> None:
    src = next(iter((work / "src").glob("*.sol")))
    if analysis is None:
        from slither import Slither

        analysis = Slither(str(src), **({"solc": solc} if solc else {}))
    target = next((c for c in analysis.contracts if c.name == contract), None)
    if target is None:
        return
    eps = harness_gen.entrypoints(target)
    eps += harness_gen.getter_entrypoints(target, eps)
    if not eps:
        return
    # The source decides the deployment strategy: a contract older than forge-std's
    # 0.8.13 floor cannot be imported, so the probe deploys it from creation bytecode
    # instead. Without this the *gas harness* failed to build on every legacy contract
    # and the loop reported it as "patched contract does not compile".
    harness_gen.write_gas_probe(work / "test" / "solsmith_gas", contract, eps,
                                harness_gen.default_ctor_args(target),
                                source=src.read_text(),
                                slither_contract=target)


def _verify(verifier, work: Path, contract: str, plan, before: str, after: str,
            findings: list[dict], facts, solc, drain_hint: str = "",
            keep: bool = False, symbolic: bool = True, static=None):
    """Synthesise the differential harness and run the tiered check.

    `keep` leaves the generated harness on disk. It is otherwise deleted in a `finally`
    even when verification failed to compile it -- which is the one case where somebody
    needs to read it, and the reason a harness that would not build could report only
    "tier=NONE" with no way to find out why.
    """
    from slither import Slither

    harness_dir = work / "test" / "solsmith"
    shutil.rmtree(harness_dir, ignore_errors=True)
    try:
        # The file is named after the *first* contract declared and the target is chosen
        # by `select_target`, so the two differ on 19 of the 143 corpus files. Deriving
        # the path from the contract name looked right for as long as they were always
        # the same, and would raise on exactly those nineteen.
        sl = Slither(str(next(iter((work / "src").glob("*.sol")))),
                     **({"solc": solc} if solc else {}))
        target = next((c for c in sl.contracts if c.name == contract), None)
        targeted = [f for f in findings
                    if any(facts.signature.split("(")[0] in str(e.get("name", ""))
                           for e in f.get("elements", []))]
        # Halved on a harness that could not deploy: each chunk embeds both contracts'
        # creation code and every actor's, so how many entrypoints fit depends on the
        # contract (two of PandaCore's rounds did not at 16). A harness that deploys is
        # rendered exactly once, at the default.
        for chunk in (harness_gen.CHUNK_ENTRYPOINTS, harness_gen.CHUNK_ENTRYPOINTS // 2,
                      harness_gen.CHUNK_ENTRYPOINTS // 4):
            harness = harness_gen.synthesise(
                harness_dir, contract, plan.equivalence_mode, before, after, target,
                targeted, drain_hint=drain_hint, pattern_ids=plan.pattern_ids, chunk=chunk)
            report = verifier.verify(
                mode=plan.equivalence_mode,
                harness_path=harness.relative_to(work),
                policy=ComparisonPolicy.for_plan(plan.pattern_ids),
                symbolic_eligible=symbolic and symbolic_eligible(facts),
                static=static,
                # The function the round changed, whose twin tier 3 must prove and whose
                # success path it must reach. A contract-scope round has none.
                target=(facts.signature.split(".")[-1].split("(")[0]
                        if "(" in facts.signature else None),
            )
            if not undeployable(report):
                break
        return report
    finally:
        if not keep:
            shutil.rmtree(harness_dir, ignore_errors=True)
