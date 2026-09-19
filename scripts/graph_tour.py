#!/usr/bin/env python3
"""A guided tour of the knowledge graph, for the terminal.

    python scripts/graph_tour.py

Neo4j Browser renders the graph beautifully and asks for a password first, which is
friction in front of an examiner and a login nobody wants to fumble live. This walks the
same material with no login and no browser: the scale, the reasoning layer, the code
layer, and -- the part that actually answers "is this a graph or a lookup table" -- a
precondition traced from a Cypher query to the decision it drives.

Every number here is read from the database at run time. Nothing is hard-coded.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.kg.store import GraphStore

BOLD, DIM, CYAN, GREEN, RESET = "\033[1m", "\033[2m", "\033[36m", "\033[32m", "\033[0m"


def rule(title: str) -> None:
    print(f"\n{BOLD}── {title} {'─' * max(0, 74 - len(title))}{RESET}")


def show(sess, cypher: str, fmt, *, limit_note: str = "") -> int:
    """Run a query, print the Cypher that produced it, then the rows."""
    print(f"{DIM}{cypher.strip()}{RESET}")
    rows = list(sess.run(cypher))
    for r in rows:
        print("   " + fmt(r))
    if limit_note:
        print(f"   {DIM}{limit_note}{RESET}")
    return len(rows)


def main() -> int:
    store = GraphStore()
    try:
        with store.session() as sess:
            rule("1. scale — what is actually in the database")
            show(sess, """
MATCH (n) RETURN labels(n)[0] AS label, count(*) AS n ORDER BY n DESC
""", lambda r: f"{r['label']:<18} {r['n']:>8,}")
            show(sess, """
MATCH ()-[r]->() RETURN type(r) AS rel, count(*) AS n ORDER BY n DESC
""", lambda r: f"{r['rel']:<18} {r['n']:>8,}")

            rule("2. the reasoning layer — why two rewrites cannot both be applied")
            print(f"{DIM}The planner solves a maximum-weight independent set over these"
                  f" edges.{RESET}")
            show(sess, """
MATCH (a:Pattern)-[r:CONFLICTS_WITH]->(b:Pattern)
RETURN a.id AS a, b.id AS b ORDER BY a
""", lambda r: f"{r['a']:<30} {CYAN}conflicts with{RESET}  {r['b']}")
            show(sess, """
MATCH (a:Pattern)-[:ENABLES]->(b:Pattern) RETURN a.id AS a, b.id AS b
""", lambda r: f"{r['a']:<30} {GREEN}enables{RESET}         {r['b']}")
            show(sess, """
MATCH (p:Pattern)-[:MAY_VIOLATE]->(s:SecurityProperty)
RETURN p.id AS p, s.id AS s
""", lambda r: f"{r['p']:<30} may violate     {r['s']}")

            rule("3. the code layer — a real deployed contract, walked")
            print(f"{DIM}`EtheramaCore` is a real Etherscan contract. Nothing about it "
                  f"was curated for this demo.{RESET}")
            show(sess, """
MATCH (c:Contract {name:'EtheramaCore'})-[:DECLARES]->(f:Function)
WHERE f.n_external_calls > 0
OPTIONAL MATCH (f)-[:GUARDED_BY]->(m:Modifier)
RETURN f.name AS fn, f.n_external_calls AS calls,
       collect(DISTINCT m.name) AS guards
ORDER BY calls DESC, fn LIMIT 8
""", lambda r: f"{r['fn']:<32} {r['calls']:>2} external call(s)   "
               f"guards: {', '.join(r['guards']) or '(none)'}")

            rule("4. where a precondition comes from — the mechanism, end to end")
            print(f"{DIM}`unprotected_state_mutation` is not a guess. It is this query."
                  f"{RESET}")
            n = show(sess, """
MATCH (f:Function)-[:GUARDED_BY]->(m:Modifier)
WHERE f.n_external_calls > 0
RETURN f.name AS fn, m.name AS guard LIMIT 6
""", lambda r: f"{r['fn']:<34} guarded by  {r['guard']}")
            tot = sess.run("MATCH (:Function)-[:GUARDED_BY]->(:Modifier) "
                           "RETURN count(*) AS n").single()["n"]
            print(f"   {DIM}showing {n} of {tot:,} GUARDED_BY edges{RESET}")

            rule("5. evidence the graph has learned from its own runs")
            ev = show(sess, """
MATCH (i:Instance)-[:EVIDENCE_FOR]->(p:Pattern)
RETURN p.id AS p, count(i) AS n, avg(i.runtime_delta) AS delta ORDER BY n DESC
""", lambda r: f"{r['p']:<30} {r['n']:>3} measured instance(s), "
               f"mean runtime {r['delta']:+.0f}" if r['delta'] is not None
               else f"{r['p']:<30} {r['n']:>3} measured instance(s)")
            if not ev:
                print(f"   {DIM}none yet — populated by `calibrate_ess.py --neo4j`"
                      f"{RESET}")
        print()
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
