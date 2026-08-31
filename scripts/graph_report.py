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
    n_pat = show("pattern-layer nodes", {k: v for k, v in nodes.items() if k not in CODE})
    e_pat = show("pattern-layer edges", {k: v for k, v in rels.items() if k not in CODE_RELS})
    print(f"\n  {'TOTAL':<18} {n_code + n_pat:>9,} nodes   {e_code + e_pat:>9,} edges")

    # A graph you never traverse is a table. Prove the edges are walkable: pick the
    # function with the most neighbours and print what `function_context` recovers.
    with store.session() as s:
        rec = s.run("""
            MATCH (f:Function)-[r:READS|WRITES|GUARDED_BY|CALLS]->()
            WITH f, count(r) AS deg ORDER BY deg DESC LIMIT 1
            RETURN f.id AS id, f.contract AS c, f.signature AS sig, deg
        """).single()

    if rec is None:
        print("\n  no traversable function -- the code layer has nodes but no edges")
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
