"""Neo4j-backed graph store. All Cypher lives here or in retrieval/retriever.py."""
from __future__ import annotations

import json
from collections.abc import Iterable
from contextlib import contextmanager
from typing import Any

from ..config import CONFIG
from .schema import (
    RELATIONSHIPS,
    SCHEMA_DDL,
    Instance,
    Pattern,
    Precondition,
    SecurityProperty,
)

FAILURE_KEYS = ("first_active", "requires")


def failure_context(active_precondition_ids: Iterable[str],
                    requires: Iterable[str] = ()) -> list[str]:
    """The context key a `FAILED_IN` edge is attached to, for one pattern.

    One definition, used by every writer and every reader. `ConstrainedRetriever`
    computes it once per candidate and records it on `RetrievalResult.failure_keys`, and
    both writers -- `optimise` and the LangGraph dual loop -- read it from there, so the
    edge a failure writes is by construction the edge the next retrieval reads.

    A single precondition, so one failed round costs one edge. Two schemes, chosen by
    `CONFIG.loop.failure_key`; the retriever passes `requires` only under "requires":

    * **first_active** (default, and the original): the alphabetically first active
      precondition. It describes the *function*, not the pattern -- on the reentrancy
      class it takes two values, `has_external_call` and `no_external_call` -- so each
      pattern's failures fall into one of two buckets by function shape.
    * **requires**: the first precondition the pattern `REQUIRES` that is active. This
      was proposed as the fix for the above (docs/BUILD_ORDER.md section 7, point 7)
      and implemented on 2026-09-24 as its default, which was wrong: stage S1 admits a
      pattern as a candidate only when *every* precondition it requires is active, so
      `requires ∩ active == requires` for every candidate and the key is a **constant
      per pattern** -- one breaker per pattern, which is GasAgent's flat global blacklist,
      the design the contextual one exists to improve on. Point 7's "7 distinct values
      against 2" counted values across patterns and never within one. Measured under the
      rule library at threshold 3 it cost ten repairs, against six for first_active.

    A key that is contextual *within* a pattern has to come from what varies across the
    functions the pattern applies to -- `active - requires` -- which the requirement key
    discards by construction. Neither scheme makes the exclusion pay, and
    `failure_blacklist_n` stays 0.
    """
    active = set(active_precondition_ids)
    scoped = sorted(active.intersection(requires))
    return scoped[:1] if scoped else sorted(active)[:1]


def _quiet_notifications() -> None:
    """Stop Neo4j's advisory notifications from burying the run's own output.

    The driver logs a WARNING for every label or relationship type a query mentions that
    the database has never seen. `function_context` mentions six -- CALLS, DECLARES,
    READS, WRITES, GUARDED_BY, and the `type`/`visibility` properties -- so a graph
    holding only the pattern layer emits several hundred words per retrieval. One
    ablation log came to 6 MB of them around a few hundred lines of results, which is not
    a cosmetic problem: it is the state of a partially built graph reported as if it were
    an error, on every single call.

    Scoped to `neo4j.notifications` and nothing else. The `neo4j` logger proper keeps its
    level, so a connection failure, an auth failure or a real Cypher error is untouched --
    suppressing those is how a database that stopped answering starts looking like a
    database with nothing in it.
    """
    import logging

    logging.getLogger("neo4j.notifications").setLevel(logging.ERROR)


class GraphStore:
    def __init__(self, uri: str | None = None, user: str | None = None, password: str | None = None):
        # Imported lazily so the pure-logic modules (planner, metrics, equivalence
        # semantics) stay importable and unit-testable without a database present.
        from neo4j import GraphDatabase

        _quiet_notifications()

        cfg = CONFIG.neo4j
        self._driver = GraphDatabase.driver(
            uri or cfg.uri, auth=(user or cfg.user, password or cfg.password)
        )

    def close(self) -> None:
        self._driver.close()

    @contextmanager
    def session(self):
        with self._driver.session() as s:
            yield s

    # ---------------------------------------------------------------- bootstrap
    def init_schema(self) -> None:
        with self.session() as s:
            for stmt in SCHEMA_DDL:
                s.run(stmt)

    def wipe(self) -> None:
        with self.session() as s:
            s.run("MATCH (n) DETACH DELETE n")

    # ---------------------------------------------------------------- pattern layer
    def upsert_precondition(self, c: Precondition) -> None:
        with self.session() as s:
            s.run(
                """MERGE (p:Precondition {id:$id})
                   SET p.description=$description, p.evaluator=$evaluator, p.params=$params""",
                id=c.id, description=c.description, evaluator=c.evaluator,
                params=json.dumps(c.params),
            )

    def upsert_security_property(self, sp: SecurityProperty) -> None:
        with self.session() as s:
            s.run(
                """MERGE (s:SecurityProperty {id:$id})
                   SET s.name=$name, s.description=$description,
                       s.witness_detectors=$witness_detectors""",
                id=sp.id, name=sp.name, description=sp.description,
                witness_detectors=sp.witness_detectors,
            )

    def upsert_pattern(self, p: Pattern) -> None:
        """Writes the node plus every outgoing pattern-layer edge."""
        with self.session() as s:
            s.run(
                """MERGE (n:Pattern {id:$id})
                   SET n.family=$family, n.name=$name, n.description=$description,
                       n.equivalence_mode=$equivalence_mode, n.solc_min=$solc_min,
                       n.solc_max=$solc_max, n.severity=$severity,
                       n.rewrite_hint=$rewrite_hint, n.tags=$tags""",
                id=p.id, family=p.family.value, name=p.name, description=p.description,
                equivalence_mode=p.equivalence_mode.value, solc_min=p.solc_min,
                solc_max=p.solc_max, severity=(p.severity.value if p.severity else None),
                rewrite_hint=p.rewrite_hint, tags=p.tags,
            )
            edges = [
                ("REQUIRES", "Precondition", p.requires),
                ("ESTABLISHES", "SecurityProperty", p.establishes),
                ("CONFLICTS_WITH", "Pattern", p.conflicts_with),
                ("ENABLES", "Pattern", p.enables),
                ("SUBSUMES", "Pattern", p.subsumes),
            ]
            for rel, label, targets in edges:
                for t in targets:
                    s.run(
                        f"""MATCH (a:Pattern {{id:$src}})
                            MERGE (b:{label} {{id:$dst}})
                            MERGE (a)-[:{rel}]->(b)""",
                        src=p.id, dst=t,
                    )

            # MAY_VIOLATE carries its guard, so the target is the *property* named by the
            # GuardedViolation and the `when` list becomes an edge property. Passing the
            # dataclass itself as a parameter is what the driver refuses -- Cypher takes
            # primitives and lists of primitives, nothing else.
            for gv in p.may_violate:
                s.run(
                    """MATCH (a:Pattern {id:$src})
                       MERGE (b:SecurityProperty {id:$dst})
                       MERGE (a)-[r:MAY_VIOLATE]->(b)
                       SET r.when = $when""",
                    src=p.id, dst=gv.property, when=list(gv.when),
                )

    def add_instance(self, inst: Instance) -> None:
        """Attach a measured before/after pair as evidence for a pattern.

        Deltas are signed integers from `forge snapshot`; negative == saved.
        """
        with self.session() as s:
            s.run(
                """MERGE (i:Instance {id:$id})
                   SET i.code_before=$code_before, i.code_after=$code_after,
                       i.solc_version=$solc_version, i.deploy_delta=$deploy_delta,
                       i.runtime_delta=$runtime_delta,
                       i.equivalence_verified=$equivalence_verified,
                       i.equivalence_tier=$equivalence_tier, i.source_repo=$source_repo
                   WITH i
                   MATCH (p:Pattern {id:$pattern_id})
                   MERGE (i)-[e:EVIDENCE_FOR]->(p)
                   SET e.deploy_delta=$deploy_delta, e.runtime_delta=$runtime_delta,
                       e.solc_version=$solc_version""",
                **inst.__dict__,
            )

    def evidence(self) -> list[dict]:
        """Every verified measurement on the graph, one row per Instance-Pattern edge.

        The projection matches `Retriever.expected_saving_score`'s query exactly --
        verified instances only, reading the delta and compiler version off the edge --
        because the whole point of the portable priors file is to be a faithful mirror
        of this. When the two disagree the planner scores the same evidence differently
        depending on whether a database happens to be reachable, which is the bug that
        once made one path report 260.6 and the other 130.3.
        """
        query = """
            MATCH (i:Instance)-[e:EVIDENCE_FOR]->(p:Pattern)
            WHERE i.equivalence_verified = true
            RETURN p.id AS pattern_id, e.runtime_delta AS runtime_delta,
                   e.deploy_delta AS deploy_delta, e.solc_version AS solc_version,
                   i.source_repo AS source_repo
        """
        with self.session() as s:
            return [dict(r) for r in s.run(query)]

    # ---------------------------------------------------------------- negative feedback
    def record_failure(self, pattern_id: str, precondition_id: str, reason: str) -> None:
        """Contextual blacklisting.

        GasAgent maintains a *flat, global* new-pattern blacklist: once a pattern fails
        it is discarded everywhere. Here the failure is attached to the structural
        context in which it occurred, so `unchecked_increment` failing inside a function
        containing a delegatecall does not disqualify it inside a pure loop. This is the
        self-improvement mechanism that a graph -- and not a JSON directory -- affords.
        """
        with self.session() as s:
            res = s.run(
                """MATCH (p:Pattern {id:$pid})
                   MERGE (c:Precondition {id:$cid})
                   MERGE (p)-[f:FAILED_IN]->(c)
                   SET f.count = coalesce(f.count,0)+1,
                       f.streak = coalesce(f.streak,0)+1,
                       f.last_reason = $reason
                   RETURN p.id AS matched""",
                pid=pattern_id, cid=precondition_id, reason=reason,
            ).single()
        if res is None:
            # A `MATCH` that finds nothing yields no rows, so every `MERGE` after it is
            # skipped and the statement succeeds having written nothing. The asymmetry is
            # the trap: an unknown *precondition* is created by its own MERGE, an unknown
            # *pattern* silently drops the write. Against an unseeded graph that means the
            # entire contextual blacklist -- the self-improvement claim over GasAgent's
            # flat global one -- is inert, with a clean run and no signal anywhere.
            raise KeyError(
                f"no Pattern {pattern_id!r} in the graph, so this failure was not "
                f"recorded. Seed it with `python scripts/build_kg.py`; if the graph is "
                f"seeded, the id is wrong (`MATCH (p:Pattern) RETURN p.id` lists them)."
            )

    def record_success(self, pattern_id: str, precondition_id: str) -> None:
        """Clear the consecutive-failure streak; keep the cumulative count.

        The counter behind the contextual blacklist was monotonic. Nothing anywhere
        credited a pattern for working -- the graph, in the words of `optimise`'s own
        comment, "only learned from failure" -- so any fixed threshold on the raw count
        eventually excludes *every* pattern that ever fails, including one that succeeds
        nine times in ten. On this corpus `vuln.cei_reorder` accrues roughly 0.29 failures
        per contract visited, so it would cross a threshold of three around the tenth
        contract and stay excluded for the rest of the class -- suppressing the principal
        reentrancy repair and reporting the loss as a funnel result.

        So the two decisions read two different numbers. `count` stays cumulative and
        drives the soft discount, which leaves every figure in docs/BUILD_ORDER.md
        interpretable. `streak` is consecutive failures since the last success and drives
        the exclusion, making it a circuit breaker rather than a sentence: a context that
        stops being wrong for a pattern lets it back in.

        That is the second axis on which this differs from GasAgent's blacklist, which is
        flat, global and permanent. This one is contextual and recoverable.

        No `MATCH`-found-nothing guard here, unlike `record_failure`: there is nothing to
        reset until a failure has been recorded, so a miss is the ordinary case.
        """
        with self.session() as s:
            s.run(
                """MATCH (p:Pattern {id:$pid})-[f:FAILED_IN]->(c:Precondition {id:$cid})
                   SET f.streak = 0""",
                pid=pattern_id, cid=precondition_id,
            )

    def record_suppression(self, pattern_id: str, active_precondition_ids: Iterable[str]) -> int:
        """Count one proposal the open breaker withheld, and return the running total.

        The half-open state. `streak` cannot supply it: an excluded pattern is never
        proposed, so it never fails again, so its streak is frozen at the threshold
        forever -- which is how a circuit breaker built here turned out to have no way
        back, and took the full system from 22 verified repairs to 0.

        So the breaker counts what it withholds. `ConstrainedRetriever` admits a trial
        every `failure_trial_every` suppressions; the trial either succeeds, and
        `record_success` zeroes the streak, or fails, and the breaker re-opens having
        spent one round establishing that the context is still wrong.

        Returned rather than stored-and-re-read because the decision is made on this
        call. Summed over the active context for the same reason `failure_streak` is:
        one pattern in one context is one breaker, however many edges carry it.
        """
        with self.session() as s:
            rec = s.run(
                """MATCH (p:Pattern {id:$pid})-[f:FAILED_IN]->(c:Precondition)
                   WHERE c.id IN $ctx
                   SET f.suppressed = coalesce(f.suppressed,0)+1
                   RETURN coalesce(sum(f.suppressed),0) AS n""",
                pid=pattern_id, ctx=list(active_precondition_ids),
            ).single()
        return int((rec["n"] if rec else 0) or 0)

    def failure_streak(self, pattern_id: str, active_precondition_ids: Iterable[str]) -> int:
        """Consecutive failures since the last success, summed over the active context."""
        with self.session() as s:
            rec = s.run(
                """MATCH (p:Pattern {id:$pid})-[f:FAILED_IN]->(c:Precondition)
                   WHERE c.id IN $ctx
                   RETURN coalesce(sum(f.streak),0) AS n""",
                pid=pattern_id, ctx=list(active_precondition_ids),
            ).single()
        return int((rec["n"] if rec else 0) or 0)

    def failure_count(self, pattern_id: str, active_precondition_ids: Iterable[str]) -> int:
        """How often this pattern has already failed in this structural context.

        The raw number, because two different decisions are made from it and they need
        different shapes: a soft discount on the pattern's score, and a hard exclusion
        once the count says the context is simply wrong for it. Returning only the
        discount is what kept the second decision from being possible -- see
        `ConstrainedRetriever`'s S3 stage.
        """
        with self.session() as s:
            rec = s.run(
                """MATCH (p:Pattern {id:$pid})-[f:FAILED_IN]->(c:Precondition)
                   WHERE c.id IN $ctx
                   RETURN coalesce(sum(f.count),0) AS n""",
                pid=pattern_id, ctx=list(active_precondition_ids),
            ).single()
        return int((rec["n"] if rec else 0) or 0)

    def failure_penalty(self, pattern_id: str, active_precondition_ids: Iterable[str]) -> float:
        """Multiplicative penalty in [0,1] from prior contextual failures.

        Deliberately left as `1/(1+n)`. The point at which this flips a plan is set by
        the competing pattern's normalised gas score, not by this curve: it was 0.0244
        (forty failures of one pattern in one context) until the 2026-09-20 priors sync
        raised that score to 0.0405, which moved the flip to twenty-one -- against the
        eighteen two passes over 31 contracts accumulate. Steepening the curve would move
        the threshold again and with it every convergence figure in docs/BUILD_ORDER.md.
        The exclusion stage gives the mechanism its range instead.

        `n` is read on the REQUIRES-scoped key (see `failure_context`), so since that key
        landed a pattern's discount counts only failures recorded where the same
        requirement made it applicable, not every failure on any function sharing an
        arbitrary first precondition.
        """
        return 1.0 / (1.0 + float(self.failure_count(pattern_id, active_precondition_ids)))

    def function_context(self, function_id: str) -> dict:
        """The graph neighbourhood a retrieved exemplar needs to be readable.

        A bare function body is often not enough to imitate safely: the reader needs the
        declarations of the state it touches, the modifiers guarding it, and the helpers
        it calls. Those are exactly `READS`/`WRITES`, `GUARDED_BY` and `CALLS`, so this
        is the one place the code layer is *traversed* rather than merely stored --
        without it the layer is a vector index over node properties and the word "graph"
        does no work.
        """
        query = """
            MATCH (f:Function {id: $fid})
            OPTIONAL MATCH (f)-[:READS|WRITES]->(v:StateVar)
            OPTIONAL MATCH (f)-[:GUARDED_BY]->(m:Modifier)
            OPTIONAL MATCH (f)-[:CALLS]->(g:Function)
            OPTIONAL MATCH (c:Contract)-[:DECLARES]->(f)
            RETURN c.name AS contract,
                   collect(DISTINCT {name: v.name, type: v.type,
                                     visibility: v.visibility}) AS state,
                   collect(DISTINCT m.name) AS modifiers,
                   collect(DISTINCT {id: g.id, signature: g.signature}) AS callees
        """
        with self.session() as s:
            rec = s.run(query, fid=function_id).single()
        if rec is None:
            return {"contract": None, "state": [], "modifiers": [], "callees": []}
        return {
            "contract": rec["contract"],
            # OPTIONAL MATCH yields a row of nulls when nothing matched, which collect()
            # turns into a single all-null map rather than an empty list.
            "state": [v for v in rec["state"] if v.get("name")],
            "modifiers": [m for m in rec["modifiers"] if m],
            "callees": [g for g in rec["callees"] if g.get("signature")],
        }

    CODE_LABELS = ("Function", "Contract", "StateVar", "Modifier")

    def drop_code_layer(self) -> None:
        """Delete the Slither-derived layer, leaving the curated pattern layer intact.

        Reloading a corpus is a routine operation and `wipe()` is too blunt for it: the
        pattern layer is hand-written and the `Instance` nodes are measured evidence,
        neither of which the corpus can regenerate. Deletion runs in batched inner
        transactions because a single `DETACH DELETE` over 200k nodes builds the whole
        undo record in memory before committing.
        """
        with self.session() as s:
            for label in self.CODE_LABELS:
                s.run(f"""MATCH (n:{label})
                          CALL {{ WITH n DETACH DELETE n }}
                          IN TRANSACTIONS OF 10000 ROWS""")

    def counts(self) -> tuple[dict[str, int], dict[str, int]]:
        """What the database actually holds, by label and by relationship type.

        Reported instead of the ingest-side tallies because they can differ: MERGE is
        idempotent, so a re-load leaves the totals flat, and an edge whose endpoint was
        never written is silently dropped. The numbers that matter are these ones.
        """
        with self.session() as s:
            nodes = {r["label"]: r["n"] for r in s.run(
                "MATCH (n) UNWIND labels(n) AS label "
                "RETURN label, count(*) AS n ORDER BY n DESC")}
            rels = {r["rel"]: r["n"] for r in s.run(
                "MATCH ()-[r]->() RETURN type(r) AS rel, count(*) AS n ORDER BY n DESC")}
        return nodes, rels

    # ---------------------------------------------------------------- code layer
    def upsert_code_graph(self, nodes: list[dict[str, Any]], edges: list[dict[str, Any]],
                          batch_size: int = 1000) -> None:
        """Bulk-load the Slither-derived dependency graph.

        Batched with UNWIND, grouped by label and relationship type. The obvious
        one-statement-per-row loop costs a network round trip per node: loading the
        1,819-function OpenZeppelin corpus that way takes minutes, and SCPatcher's
        5,000-contract graph would be worse than linear in wall clock for no reason.
        Labels and relationship types cannot be parameterised in Cypher, which is why
        they are grouped and interpolated rather than passed as arguments -- both come
        from our own vocabulary in `schema.RELATIONSHIPS`, never from scraped input.
        """
        by_label: dict[str, list[dict]] = {}
        for n in nodes:
            row = dict(n)
            by_label.setdefault(row.pop("__label"), []).append(row)

        by_rel: dict[str, list[dict]] = {}
        for e in edges:
            by_rel.setdefault(e["rel"], []).append(
                {"src": e["src"], "dst": e["dst"], "props": e.get("props", {})})

        with self.session() as s:
            for label, rows in by_label.items():
                for i in range(0, len(rows), batch_size):
                    s.run(
                        f"""UNWIND $rows AS row
                            MERGE (x:{label} {{id: row.id}})
                            SET x += row""",
                        rows=rows[i:i + batch_size],
                    )
            for rel, rows in by_rel.items():
                # The endpoint labels come from the declared vocabulary, so the MERGE can
                # be written against `(a:Contract {id: ...})` and hit the uniqueness
                # index. Written label-free -- `MATCH (a {id: row.src})` -- the planner
                # has no index to use and falls back to a full node scan *per row*: at
                # 250k nodes and 250k edges that is 6e10 comparisons, which is how the
                # first attempt at this load managed to hang the database.
                a_lab, b_lab = RELATIONSHIPS.get(rel, ("", ""))[:2]
                a_m = f"a:{a_lab}" if a_lab else "a"
                b_m = f"b:{b_lab}" if b_lab else "b"
                for i in range(0, len(rows), batch_size):
                    s.run(
                        f"""UNWIND $rows AS row
                            MATCH ({a_m} {{id: row.src}})
                            MATCH ({b_m} {{id: row.dst}})
                            MERGE (a)-[r:{rel}]->(b)
                            SET r += row.props""",
                        rows=rows[i:i + batch_size],
                    )
