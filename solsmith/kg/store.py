"""Neo4j-backed graph store. All Cypher lives here or in retrieval/retriever.py."""
from __future__ import annotations

import json
from collections.abc import Iterable
from contextlib import contextmanager
from typing import Any

from ..config import CONFIG
from .schema import SCHEMA_DDL, Instance, Pattern, Precondition, SecurityProperty


class GraphStore:
    def __init__(self, uri: str | None = None, user: str | None = None, password: str | None = None):
        # Imported lazily so the pure-logic modules (planner, metrics, equivalence
        # semantics) stay importable and unit-testable without a database present.
        from neo4j import GraphDatabase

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
            s.run(
                """MATCH (p:Pattern {id:$pid})
                   MERGE (c:Precondition {id:$cid})
                   MERGE (p)-[f:FAILED_IN]->(c)
                   SET f.count = coalesce(f.count,0)+1,
                       f.last_reason = $reason""",
                pid=pattern_id, cid=precondition_id, reason=reason,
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

    # ---------------------------------------------------------------- code layer
    def upsert_code_graph(self, nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> None:
        """Bulk-load the Slither-derived dependency graph for one project."""
        with self.session() as s:
            for n in nodes:
                label = n.pop("__label")
                s.run(f"MERGE (x:{label} {{id:$id}}) SET x += $props", id=n["id"], props=n)
            for e in edges:
                rel = e["rel"]
                s.run(
                    f"""MATCH (a {{id:$src}}), (b {{id:$dst}})
                        MERGE (a)-[r:{rel}]->(b)
                        SET r += $props""",
                    src=e["src"], dst=e["dst"], props=e.get("props", {}),
                )
