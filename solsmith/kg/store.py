"""Neo4j-backed graph store. All Cypher lives here or in retrieval/retriever.py."""
from __future__ import annotations

import json
from collections.abc import Iterable
from contextlib import contextmanager
from typing import Any

from ..config import CONFIG
from .schema import (
    RELATIONSHIPS, SCHEMA_DDL, Instance, Pattern, Precondition, SecurityProperty,
)


def failure_context(active_precondition_ids: Iterable[str]) -> list[str]:
    """The context key a `FAILED_IN` edge is attached to.

    One definition, used by both writers -- the LangGraph dual loop and `optimise` --
    because `failure_penalty` sums over every edge whose precondition is currently
    active, so two writers disagreeing about how many edges a failure earns would make
    the penalty depend on which loop produced the evidence rather than on the evidence.

    A single precondition, so one failed round costs one edge. Which one is admittedly
    arbitrary: it is the alphabetically first active precondition, not the one that best
    explains the failure, and a better key would be the subset the pattern actually
    `REQUIRES`. That change is deferred rather than smuggled in, because the convergence
    figures already recorded in docs/BUILD_ORDER.md were measured under this key.
    """
    return sorted(active_precondition_ids)[:1]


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

    def failure_penalty(self, pattern_id: str, active_precondition_ids: Iterable[str]) -> float:
        """Multiplicative penalty in [0,1] from prior contextual failures."""
        with self.session() as s:
            rec = s.run(
                """MATCH (p:Pattern {id:$pid})-[f:FAILED_IN]->(c:Precondition)
                   WHERE c.id IN $ctx
                   RETURN coalesce(sum(f.count),0) AS n""",
                pid=pattern_id, ctx=list(active_precondition_ids),
            ).single()
        n = (rec["n"] if rec else 0) or 0
        return 1.0 / (1.0 + float(n))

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
