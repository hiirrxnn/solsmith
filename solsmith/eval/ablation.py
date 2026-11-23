"""RQ4: which components are load-bearing?

Seven components are claimed as contributions. Until this module they were claimed and
named -- `eval/metrics.ABLATIONS` was a dictionary of English descriptions with nothing
behind it -- so the honest answer to "does the planner matter?" was that nobody had run
the system without one.

Each arm disables exactly one mechanism and changes nothing else. The pattern library,
the corpus, the patcher and the compiler are held fixed, so a difference in the funnel
is attributable to the switch that moved.

## Two kinds of arm, and why the distinction decides how to read the table

Five arms weaken **what gets proposed** -- `no_code_rag`, `no_exemplar_properties`,
`no_constraints`, `no_safety_edges`, `no_planner`. Acceptance is untouched, so a repair
verified under one of these is verified in exactly the sense it is under `full`, and
verified counts compare directly. The first two change only what the patch prompt shows,
and the rule library reads no prompt, so on the deterministic patcher they are the full
system by construction.

Two arms weaken **what gets accepted** -- `no_outer_loop` and `no_symbolic`. Their
verified counts are *not* comparable with `full`'s, because the word means something
weaker. Comparing them anyway is the mistake the whole project exists to refuse: an
arm that checks less accepts more, and reporting that as "the ablation performs better"
is how detector-only verification came to look adequate in prior work.

So `no_outer_loop` runs the full oracle anyway and simply does not let it decide. The
number it reports is not how many patches it accepted, but **how many of those the full
oracle refutes** -- patches that compile, pass the author's tests, satisfy Slither, and
are still wrong. That is the correctness guarantee prior work actually offers, measured
in the only currency that matters here, and it is a stronger result than a funnel diff.

One thing `no_outer_loop` is *not*: a relabelling of the full system's equivalence
rejections. Shipping a patch changes what the next round sees, so the two arms diverge
after the first acceptance -- on `unchecked_low_level_calls` one contract accepted an
early round and the rule library then had nothing left to do on the patched source,
no-opping twelve later rounds where the full system had five reach the verifier. The
runner checks the totals before splitting the refutations and declines to split them when
they disagree.

`no_feedback` is different again: it needs a graph and at least two passes over the same
corpus, because a `FAILED_IN` edge written in pass one can only change retrieval in pass
two. Running it single-pass measures nothing, which the runner says out loud rather than
reporting a spurious zero -- `run_ablation.py` now exits non-zero on `no_feedback`
without `--graph` instead of printing that zero.

Both arms need both passes, which is not obvious: it looks as though `no_feedback` could
be measured in one, since it writes no `FAILED_IN` edges and its second pass would see
the same graph as its first. It would not. `optimise` also writes `Instance` and
`EVIDENCE_FOR` on every upheld round, in *every* arm, so pass one moves the ESS evidence
that pass two plans against. Comparing a two-pass `full` against a one-pass
`no_feedback` would charge that difference to feedback. And `--graph` forces `--jobs 1`,
because with four workers which contract sees which edge is a race and an ablation that
does not reproduce measures nothing.

## There is deliberately no `no_kg` arm

`eval/metrics.ABLATIONS` used to name one, described as "flat RAG over pattern text, no
graph". It cannot be built honestly. The pattern layer *is* the graph: remove it and
there are no preconditions to filter on, no MAY_VIOLATE edges, no CONFLICTS_WITH, no
equivalence mode per family, and therefore no system left to ablate -- the arm would
measure the difference between SolSmith and a text file, and attribute all of it to "the
KG".

What the graph contributes is separable into five mechanisms, and each has its own arm:
`no_constraints` (REQUIRES), `no_safety_edges` (MAY_VIOLATE), `no_planner`
(CONFLICTS_WITH and ENABLES), `no_code_rag` (the code layer's k-NN), `no_feedback`
(FAILED_IN). Five specific losses are a stronger claim than one vague one, and each is
attributable to an edge type a reader can look up in `kg/schema.py`.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Ablation:
    """One arm. Every flag defaults to the full system, so an arm names its own loss."""

    name: str
    description: str
    code_rag: bool = True          # code-layer RAG exemplars in the patch prompt
    # Exemplars ranked first by whether they hold what the round must establish or keep
    # (pattern ESTABLISHES + the target's holds, against the bridge's LACKS), then by the
    # paper's score. Off, the order is SCPatcher's alone -- what the thesis measured.
    exemplar_properties: bool = True
    constraints: bool = True       # S1: REQUIRES preconditions must hold
    safety_edges: bool = True      # S2: MAY_VIOLATE exclusion
    planner: bool = True           # MWIS over CONFLICTS_WITH, + ENABLES synergy
    outer_loop: bool = True        # equivalence gates acceptance
    symbolic: bool = True          # T3 attempted where eligible
    feedback: bool = True          # FAILED_IN edges written on rejection

    @property
    def weakens_acceptance(self) -> bool:
        """True when this arm's `verified` count is not comparable with the full arm's.

        Read by the runner, which refuses to print those two columns side by side
        without saying so.
        """
        return not (self.outer_loop and self.symbolic)

    @property
    def disabled(self) -> str:
        off = [f for f in ("code_rag", "exemplar_properties", "constraints",
                           "safety_edges", "planner", "outer_loop", "symbolic", "feedback")
               if not getattr(self, f)]
        return ", ".join(off) or "(nothing)"

    @property
    def needs_graph(self) -> bool:
        """Arms that cannot be measured without Neo4j and a repeated pass."""
        return not self.feedback


ABLATIONS: dict[str, Ablation] = {
    "full": Ablation(
        "full", "complete SolSmith"),
    "no_code_rag": Ablation(
        "no_code_rag",
        "no code-layer exemplars in the patch prompt -- isolates SCPatcher's k-NN half"
        " from the pattern layer, which every arm keeps",
        code_rag=False),
    "no_exemplar_properties": Ablation(
        "no_exemplar_properties",
        "rank exemplars by similarity and trust alone, as SCPatcher does, ignoring what"
        " the bridge layer says they lack -- isolates the pattern-aware stage. The rule"
        " library reads no exemplars, so only an LLM arm can move",
        exemplar_properties=False),
    "no_constraints": Ablation(
        "no_constraints",
        "propose every pattern in scope, unfiltered by REQUIRES -- the GasAgent-style"
        " retrieval baseline, which ranks by similarity and checks applicability never",
        constraints=False),
    "no_safety_edges": Ablation(
        "no_safety_edges",
        "keep MAY_VIOLATE out of retrieval; catch the damage post-hoc instead --"
        " isolates the gas/security tension modelling",
        safety_edges=False),
    "no_planner": Ablation(
        "no_planner",
        "apply candidates greedily by score, ignoring CONFLICTS_WITH -- isolates joint"
        " planning from the retrieval that feeds it",
        planner=False),
    "no_outer_loop": Ablation(
        "no_outer_loop",
        "compile + author tests + Slither only, no equivalence check -- reproduces the"
        " correctness guarantee prior work actually offers",
        outer_loop=False),
    "no_symbolic": Ablation(
        "no_symbolic",
        "T1+T2 only, never escalate to a proof -- isolates the value of tier 3",
        symbolic=False),
    "no_feedback": Ablation(
        "no_feedback",
        "never write FAILED_IN edges -- isolates self-improvement. Needs a graph and two"
        " passes over the corpus; a single pass measures nothing",
        feedback=False),
}

FULL = ABLATIONS["full"]


def get(name: str) -> Ablation:
    """Look up an arm, failing loudly on a typo.

    A misspelled arm silently falling back to `full` would produce a table of identical
    columns and an unfalsifiable claim that every component is unnecessary.
    """
    try:
        return ABLATIONS[name]
    except KeyError:
        raise KeyError(
            f"unknown ablation {name!r}; known arms: {', '.join(ABLATIONS)}"
        ) from None
