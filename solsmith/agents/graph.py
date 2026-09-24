"""The dual loop, as a LangGraph state machine.

    RETRIEVE -> PLAN -> PATCH -> [ INNER: build/test/measure ] -> [ OUTER: safety+equivalence ]
                  ^                        |                              |
                  |                    fail: compile/test             fail: regression /
                  |                        v                          equivalence / vacuous
                  +--------------------- REFINE <--------------------------+
                                             |
                                      accept / stop -> COMMIT (write evidence to KG)

Loop assignment differs from SolAgent, deliberately. There the inner loop is Forge
correctness and the outer is Slither security. Here the outer loop is safety AND
behavioural equivalence, because under a joint objective the dominant failure mode is
not "insecure" but "no longer the same program". An optimization that passes every test
the author wrote and raises no Slither finding can still be wrong; only a differential
oracle catches it.

Stopping follows SolAgent sec 3.3.4 -- success, stagnation over N rounds, or oscillation
detected by feedback-digest similarity above tau -- because that part of their design is
sound and worth reusing rather than reinventing.
"""
from __future__ import annotations

import difflib
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal, TypedDict

from ..config import CONFIG
from ..kg.schema import EquivalenceMode
from ..kg.store import failure_context


class Reject(str, Enum):
    COMPILE = "COMPILE"
    TEST = "TEST"
    EQUIVALENCE = "EQUIVALENCE"
    PATCH_VACUOUS = "PATCH_VACUOUS"      # the patcher returned the source unchanged
    REPAIR_VACUOUS = "REPAIR_VACUOUS"    # the repair changed code but not exploitability
    REGRESSION = "REGRESSION"
    GAS_REGRESSION = "GAS_REGRESSION"


class Stop(str, Enum):
    SUCCESS = "SUCCESS"
    STAGNATION = "STAGNATION"
    OSCILLATION = "OSCILLATION"
    BUDGET = "BUDGET"


@dataclass
class RoundRecord:
    index: int
    plan_ids: list[str] = field(default_factory=list)
    digest: str = ""
    rejected: Reject | None = None
    objective: float = 0.0
    gas_summary: str = ""
    equivalence_summary: str = ""


class SolSmithState(TypedDict, total=False):
    # --- inputs ---
    project_root: str
    contract: str
    source: str
    solc: str
    # --- working ---
    facts: Any
    retrieval: Any
    plan: Any
    candidate_source: str
    # Must be declared here, not merely set: LangGraph builds one channel per key in
    # this schema and discards anything a node returns that is not among them. An
    # undeclared flag silently vanishes between nodes and every reader sees its default.
    patch_changed_source: bool
    round: int
    history: list[RoundRecord]
    # --- feedback ---
    forge_before: Any
    forge_after: Any
    gas_delta: Any
    sec_delta: Any
    equivalence: Any
    reject: Reject | None
    reject_detail: str
    counterexample: dict | None
    # --- output ---
    best_source: str
    best_objective: float
    stop_reason: Stop | None
    tokens: int
    # Split as well as summed: prompt and completion tokens carry different prices, and
    # RQ6's cost column cannot be recovered from the total alone.
    prompt_tokens: int
    completion_tokens: int


# ---------------------------------------------------------------------- stopping
def is_stagnant(history: list[RoundRecord], n: int) -> bool:
    if len(history) < n + 1:
        return False
    recent = history[-(n + 1):]
    return all(r.objective <= recent[0].objective for r in recent[1:])


def is_oscillating(history: list[RoundRecord], tau: float) -> bool:
    """Identical feedback two rounds running means the agent is stuck."""
    if len(history) < 2:
        return False
    a, b = history[-1].digest, history[-2].digest
    if not a or not b:
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() > tau


def should_stop(state: SolSmithState) -> Stop | None:
    cfg = CONFIG.loop
    hist = state.get("history", [])
    if state.get("reject") is None and state.get("round", 0) > 0:
        return Stop.SUCCESS
    if state.get("round", 0) >= cfg.max_rounds:
        return Stop.BUDGET
    if is_oscillating(hist, cfg.oscillation_tau):
        return Stop.OSCILLATION
    if is_stagnant(hist, cfg.stagnation_n):
        return Stop.STAGNATION
    return None


# ---------------------------------------------------------------------- nodes
def make_nodes(retriever, planner, patcher, forge, verifier, store,
               slither_delta_fn, measure_fn, persist=None) -> dict[str, Callable]:
    """Bind collaborators once; each node stays a pure state -> state function.

    `persist(state)` writes the candidate source to wherever the build reads from. It is
    a collaborator rather than something this module does itself because the graph has
    no business knowing about the filesystem -- but it has to happen *between* PATCH and
    the inner loop. Without it `n_inner` compiles and tests whatever is still on disk,
    which is the unpatched contract: every round passes its build and tests for the
    trivial reason that the patch was never applied.
    """

    def n_retrieve(s: SolSmithState) -> SolSmithState:
        s["retrieval"] = retriever.retrieve(s["facts"])
        return s

    def n_plan(s: SolSmithState) -> SolSmithState:
        s["plan"] = planner.plan(s["retrieval"])
        return s

    def n_patch(s: SolSmithState) -> SolSmithState:
        reject = s.get("reject")
        if reject:
            r = patcher.refine(reject.value, s.get("reject_detail", ""),
                               s.get("candidate_source", s["source"]), s["source"],
                               s.get("counterexample"))
        else:
            r = patcher.apply(s["plan"], s["facts"], s["source"], s["contract"],
                              s["facts"].holds_properties)
        baseline = s.get("candidate_source", s["source"]) if s.get("reject") else s["source"]
        s["candidate_source"] = r.source
        s["patch_changed_source"] = r.source.strip() != baseline.strip()
        s["prompt_tokens"] = s.get("prompt_tokens", 0) + r.prompt_tokens
        s["completion_tokens"] = s.get("completion_tokens", 0) + r.completion_tokens
        s["tokens"] = s.get("tokens", 0) + r.prompt_tokens + r.completion_tokens
        s["round"] = s.get("round", 0) + 1
        if persist is not None:
            persist(s)
        return s

    def n_inner(s: SolSmithState) -> SolSmithState:
        """Inner loop: does it build, and does it still pass the author's tests."""
        fb = forge.measure(s["contract"], stop_on_failure=True)
        s["forge_after"] = fb
        # `""`, not None. The refine call reads this with `.get("reject_detail", "")`,
        # and `.get` returns a stored None rather than the default -- so a rejection
        # that set no detail put the literal string "None" into the model's prompt.
        s["reject"] = None
        s["reject_detail"] = ""
        if not fb.compiled:
            s["reject"] = Reject.COMPILE
            s["reject_detail"] = "\n".join(fb.compile_errors[:5])
        elif fb.failures:
            s["reject"] = Reject.TEST
            s["reject_detail"] = "\n".join(
                f"{f['test']}: {f['reason']}" for f in fb.failures[:5])
        return s

    def n_outer(s: SolSmithState) -> SolSmithState:
        """Outer loop: safety regression, then behavioural equivalence."""
        # A round that returned the source unchanged has achieved nothing, and every
        # check below would pass it: it is trivially equivalent, introduces no finding
        # and regresses no gas. CONDITIONAL rounds already have REPAIR_VACUOUS for the
        # analogous case; without this, STRICT rounds silently bank a no-op as a success
        # and the headline rate counts patches that were never made.
        if not s.get("patch_changed_source", True):
            s["reject"] = Reject.PATCH_VACUOUS
            s["reject_detail"] = "patcher returned the source unchanged"
            return s

        delta = slither_delta_fn(s)
        s["sec_delta"] = delta
        if delta.has_regression:
            s["reject"] = Reject.REGRESSION
            s["reject_detail"] = delta.summary()
            return s

        rep = verifier(s)
        s["equivalence"] = rep
        if not rep.benign_equivalent:
            s["reject"] = Reject.EQUIVALENCE
            s["reject_detail"] = rep.summary()
            s["counterexample"] = next(
                (t.counterexample for t in rep.tiers if t.counterexample), None)
            return s
        if (rep.mode is EquivalenceMode.CONDITIONAL
                and rep.adversarial_divergent is False):
            s["reject"] = Reject.REPAIR_VACUOUS
            s["reject_detail"] = ("patched contract is still exploitable by the "
                                  "adversarial harness")
            return s

        gd = measure_fn(s)
        s["gas_delta"] = gd
        if gd.regressions and not gd.improved:
            s["reject"] = Reject.GAS_REGRESSION
            s["reject_detail"] = gd.summary()
        return s

    def n_record(s: SolSmithState) -> SolSmithState:
        plan = s.get("plan")
        fb = s.get("forge_after")
        rec = RoundRecord(
            index=s.get("round", 0),
            plan_ids=plan.pattern_ids if plan else [],
            digest=(fb.digest() if fb else "") + "|" + str(s.get("reject")),
            rejected=s.get("reject"),
            objective=(plan.objective if plan and not s.get("reject") else 0.0),
            gas_summary=s["gas_delta"].summary() if s.get("gas_delta") else "",
            equivalence_summary=s["equivalence"].summary() if s.get("equivalence") else "",
        )
        s.setdefault("history", []).append(rec)

        if not s.get("reject") and rec.objective >= s.get("best_objective", float("-inf")):
            s["best_source"] = s["candidate_source"]
            s["best_objective"] = rec.objective
        elif (reject_value := getattr(s.get("reject"), "value", None)) and s.get("plan") \
                and store is not None:
            # Contextual negative feedback: attribute the failure to the plan's patterns
            # under the preconditions that were active. See GraphStore.record_failure.
            # The store is optional throughout -- analysis and the deterministic loop
            # both run without a database -- so a missing one means "do not record",
            # not "crash the round".
            retrieval = s["retrieval"]
            for pid in s["plan"].pattern_ids:
                # The key the retriever read this pattern's feedback on; see
                # `RetrievalResult.failure_keys`. Recomputing it here is how the two
                # writers and the reader would drift apart.
                key = retrieval.failure_keys.get(pid) or failure_context(
                    retrieval.active_preconditions)
                for cid in key:
                    store.record_failure(pid, cid, reject_value)
        s["stop_reason"] = should_stop(s)
        return s

    return {"retrieve": n_retrieve, "plan": n_plan, "patch": n_patch,
            "inner": n_inner, "outer": n_outer, "record": n_record}


def route(s: SolSmithState) -> Literal["patch", "outer", "done"]:
    if s.get("stop_reason") is not None:
        return "done"
    if s.get("reject") in (Reject.COMPILE, Reject.TEST):
        return "patch"
    if s.get("reject") is not None:
        return "patch"
    return "done"


def build_dual_loop(**collaborators):
    """Assemble the LangGraph app."""
    from langgraph.graph import END, StateGraph

    nodes = make_nodes(**collaborators)
    g = StateGraph(SolSmithState)
    for name, fn in nodes.items():
        g.add_node(name, fn)

    g.set_entry_point("retrieve")
    g.add_edge("retrieve", "plan")
    g.add_edge("plan", "patch")
    g.add_edge("patch", "inner")

    # Inner-loop failures skip the (expensive) outer loop entirely.
    g.add_conditional_edges(
        "inner",
        lambda s: "record" if s.get("reject") else "outer",
        {"record": "record", "outer": "outer"},
    )
    g.add_edge("outer", "record")
    g.add_conditional_edges("record", route, {"patch": "patch", "done": END})
    return g.compile()
