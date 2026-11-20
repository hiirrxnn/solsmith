#!/usr/bin/env python3
"""What the knowledge graph actually holds, both layers, with a traversal sample.

Counting nodes proves the load ran. It does not prove the graph is *usable*, which is
the claim that matters: a code layer whose edges are never walked is a vector store with
extra steps. So this also runs `function_context` over a real function and prints the
neighbourhood it returns.
"""
from __future__ import annotations

import sys

from solsmith.kg.store import GraphStore

CODE = {"Contract", "Function", "StateVar", "Modifier"}
CODE_RELS = {"DECLARES", "OWNS", "CALLS", "READS", "WRITES", "GUARDED_BY", "INHERITS"}
# Written by scripts/kg_extend.py: the edges that join the two layers, and the oracle's
# verdicts. Counted on their own line -- folded into "pattern layer" they would report
# some 400,000 pattern-layer edges for a layer that has 111 of its own.
BRIDGE = {"Verdict", "Provenance"}
BRIDGE_RELS = {"SATISFIES", "LACKS", "APPLICABLE", "ON", "USED"}


def main() -> int:
    store = GraphStore()
    nodes, rels = store.counts()

    def show(title: str, rows: dict[str, int]) -> int:
        total = sum(rows.values())
        print(f"\n  {title}  {total:,}")
        for k, v in sorted(rows.items(), key=lambda kv: -kv[1]):
            print(f"      {k:<18} {v:>9,}")
        return total

    print("─" * 62)
    n_code = show("code-layer nodes", {k: v for k, v in nodes.items() if k in CODE})
    e_code = show("code-layer edges", {k: v for k, v in rels.items() if k in CODE_RELS})
    n_pat = show("pattern-layer nodes",
                 {k: v for k, v in nodes.items() if k not in CODE | BRIDGE})
    e_pat = show("pattern-layer edges",
                 {k: v for k, v in rels.items() if k not in CODE_RELS | BRIDGE_RELS})
    n_br = e_br = 0
    if any(k in BRIDGE_RELS for k in rels):
        n_br = show("verdict nodes (kg_extend)", {k: v for k, v in nodes.items() if k in BRIDGE})
        e_br = show("edges joining the layers (kg_extend)",
                    {k: v for k, v in rels.items() if k in BRIDGE_RELS})
    print(f"\n  {'TOTAL':<18} {n_code + n_pat + n_br:>9,} nodes   "
          f"{e_code + e_pat + e_br:>9,} edges")

    # A graph you never traverse is a table. Prove the edges are walkable: pick the
    # function with the most neighbours and print what `function_context` recovers.
    with store.session() as s:
        rec = s.run("""
            MATCH (f:Function)-[r:READS|WRITES|GUARDED_BY|CALLS]->()
            WITH f, count(r) AS deg ORDER BY deg DESC LIMIT 1
            RETURN f.id AS id, f.contract AS c, f.signature AS sig, deg
        """).single()

    if rec is None:
        # Two different failures reach this branch and they want opposite responses, so
        # the message has to name which one. Reporting "has nodes but no edges" against a
        # code layer of zero nodes sends the reader after a missing-edge bug when the
        # graph is simply not in this database -- which is the live hazard here, because
        # two Neo4j instances contend for 7687 and only the container's has the code
        # layer. This is the pre-flight check the demo runs; it has to be readable.
        if n_code == 0:
            print("\n  the code layer is EMPTY -- 0 nodes, not a missing-edge problem.")
            print("  Retrieval will return nothing and say nothing. Most likely this is")
            print("  the wrong Neo4j: the 211,937-node graph lives in the Docker volume")
            print("  (./.neo4j/data), while a native install carries the pattern layer")
            print("  only. See docs/DEMO.md. To build it here instead:")
            print("      solsmith index --corpus <dir> --neo4j     (hours)")
        else:
            print(f"\n  no traversable function -- the code layer has {n_code:,} nodes "
                  f"and no READS/WRITES/GUARDED_BY/CALLS edges between them")
        store.close()
        return 1

    ctx = store.function_context(rec["id"])
    print(f"\n  busiest neighbourhood: {rec['c']}.{rec['sig']}  ({rec['deg']} edges)")
    state = ", ".join(f"{v['type']} {v['name']}" for v in ctx["state"][:6])
    mods = ", ".join(ctx["modifiers"])
    calls = ", ".join(g["signature"] for g in ctx["callees"][:6])
    print(f"      contract   {ctx['contract']}")
    print(f"      state      {state or '-'}")
    print(f"      modifiers  {mods or '-'}")
    print(f"      calls      {calls or '-'}")
    print("─" * 62)
    store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
