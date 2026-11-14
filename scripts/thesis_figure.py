"""Draw the thesis's two graph figures from Neo4j: the pattern layer and the pipeline.

A figure drawn by hand is the one number in the document nothing regenerates: the midterm's
showed 16 rewrites and 6 security properties beside a text that said 19 and 9. This reads
the nodes, edges and counts from the live graph and lays them out with Graphviz, so the
figures are the graph:

* docs/thesis/figures/kg_reasoning_layer.png -- every rewrite, precondition and property
* docs/thesis/figures/pipeline.pdf           -- the five stages, with the graph's counts

    python scripts/thesis_figure.py            # needs Neo4j up and `dot` on PATH
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

OUT = Path("docs/thesis/figures/kg_reasoning_layer.png")
PIPELINE = Path("docs/thesis/figures/pipeline.pdf")
FILL = {"pre": "#DDE5DD", "gas": "#E8A33D", "vuln": "#2A9D8F", "prop": "#5B7DB1"}
EDGE = {
    "REQUIRES": 'color="#9AA3B2", penwidth=1.1, arrowsize=0.7',
    "ESTABLISHES": 'color="#2A9D8F", penwidth=1.4, arrowsize=0.7',
    "MAY_VIOLATE": 'color="#C8475A", penwidth=1.4, style=dashed, arrowsize=0.7',
    "CONFLICTS_WITH": 'color="#C8475A", penwidth=2.6, dir=both',
    "ENABLES": 'color="#C08A1E", penwidth=2.2',
    "SUBSUMES": 'color="#5B7DB1", penwidth=2.2',
}


def short(node_id: str) -> str:
    return node_id.split(".", 1)[-1]


def read_graph() -> tuple[dict[str, list[str]], list[tuple[str, str, str]], dict[str, int]]:
    from solsmith.kg.store import GraphStore

    store = GraphStore()
    try:
        with store._driver.session() as ses:
            patterns = [(r["id"], r["family"]) for r in ses.run(
                "MATCH (p:Pattern) RETURN p.id AS id, p.family AS family")]
            pre = sorted(r["id"] for r in ses.run("MATCH (n:Precondition) RETURN n.id AS id"))
            prop = sorted(r["id"] for r in ses.run("MATCH (n:SecurityProperty) RETURN n.id AS id"))
            edges = [(r["a"], r["t"], r["b"]) for r in ses.run(
                "MATCH (a:Pattern)-[r:REQUIRES|ESTABLISHES|MAY_VIOLATE|CONFLICTS_WITH|ENABLES|SUBSUMES]->(b) "
                "RETURN a.id AS a, type(r) AS t, b.id AS b")]
        counts, _ = store.counts()
    finally:
        store.close()
    half = (len(pre) + 1) // 2
    columns = {
        "Preconditions": pre[:half],
        "Preconditions (cont.)": pre[half:],
        "Gas rewrites": sorted(p for p, family in patterns if family == "GAS"),
        "Security rewrites": sorted(p for p, family in patterns if family != "GAS"),
        "Security properties": prop,
    }
    return columns, edges, counts


def dot_source(columns: dict[str, list[str]], edges: list[tuple[str, str, str]]) -> str:
    kinds = ["pre", "pre", "gas", "vuln", "prop"]
    out = [
        "digraph kg {",
        '  graph [rankdir=LR, ranksep=2.3, nodesep=0.16, splines=true, bgcolor="white", dpi=170];',
        ('  node [shape=box, style="rounded,filled", penwidth=0, fontname="Helvetica", '
         'fontsize=17, margin="0.14,0.05", height=0.36];'),
        "  edge [arrowsize=0.8];",
    ]
    heads = []
    for i, ((title, members), kind) in enumerate(zip(columns.items(), kinds)):
        head = f"head{i}"
        heads.append(head)
        colour = "#1F2937" if kind == "pre" else "white"
        out.append("  { rank=same;")
        out.append(f'    {head} [label="{title}", shape=plaintext, style="", '
                   'fontname="Helvetica-Bold", fontsize=19, fontcolor="#1B2A49"];')
        for m in members:
            out.append(f'    "{m}" [label="{short(m)}", fillcolor="{FILL[kind]}", fontcolor="{colour}"];')
        # Flat invisible edges fix the order down the column: heading, then alphabetical.
        chain = " -> ".join([head, *(f'"{m}"' for m in members)])
        out.append(f"    {chain} [style=invis];")
        out.append("  }")
    out.append("  " + " -> ".join(heads) + " [style=invis];")
    seen: set[tuple[str, str]] = set()
    for a, kind, b in sorted(edges):
        if kind == "CONFLICTS_WITH":            # stored both ways; drawn once, double-headed
            pair = (min(a, b), max(a, b))
            if pair in seen:
                continue
            seen.add(pair)
        out.append(f'  "{a}" -> "{b}" [constraint=false, {EDGE[kind]}];')
    out.append("}")
    return "\n".join(out) + "\n"


def pipeline_source(counts: dict[str, int]) -> str:
    """The five stages around the graph, labelled with what the graph holds today."""
    code = sum(counts.get(k, 0) for k in ("Contract", "Function", "StateVar", "Modifier"))
    kg = (f"<<b>Knowledge graph (Neo4j)</b><br/>pattern layer: {counts['Pattern']} rewrites, "
          f"{counts['Precondition']} preconditions, {counts['SecurityProperty']} security "
          f"properties<br/>code layer: {code:,} nodes from {counts['Contract']:,} real contracts>")
    stage = {
        "e1": "<<b>1. Extract</b><br/>Slither facts<br/>per function>",
        "r2": "<<b>2. Retrieve</b><br/>S1 preconditions<br/>S2 safety edges<br/>S3 blacklist, S4 rank>",
        "p3": "<<b>3. Plan</b><br/>max-weight set<br/>without conflicts<br/>&alpha; gas, &beta; security>",
        "p4": "<<b>4. Patch</b><br/>rule library, or<br/>LLM with graph<br/>exemplars>",
        "v5": ("<<b>5. Verify</b><br/>T1 Slither delta<br/>T2 differential fuzz<br/>"
               "and attacker<br/>T3 symbolic proof>"),
    }
    out = [
        "digraph pipeline {",
        '  graph [rankdir=TB, nodesep=0.22, ranksep=0.6, fontname="Times-Roman"];',
        '  node [fontname="Times-Roman", fontsize=14, shape=box, style=rounded, penwidth=1.3];',
        '  edge [fontname="Times-Italic", fontsize=12, penwidth=1.3];',
        f'  kg [shape=cylinder, style="", margin="0.3,0.12", label={kg}];',
        '  src [shape=note, style="", label="Solidity\\ncontract"];',
        '  out [shape=note, style="", label="Verified\\npatch"];',
    ]
    out += [f"  {k} [label={v}];" for k, v in stage.items()]
    out += [
        "  { rank=same; src; e1; r2; p3; p4; v5; out; }",
        "  src -> e1 -> r2 -> p3 -> p4 -> v5 -> out;",
        '  kg -> r2 [label=" reads"];',
        '  kg -> p3 [label=" conflicts"];',
        '  kg -> p4 [label=" exemplars"];',
        '  v5 -> kg [style=dashed, label=" verdicts written back"];',
        # The retry loop runs under the row: through a label node one rank below, drawn
        # from Retrieve with the arrowhead at its tail so the ranking still points down.
        ('  back [shape=plaintext, fontname="Times-Italic", fontsize=12, '
         'label="rejected: reason recorded, next round"];'),
        '  v5:s -> back:e [style=dashed, arrowhead=none];',
        '  r2:s -> back:w [style=dashed, dir=back];',
        "}",
    ]
    return "\n".join(out) + "\n"


def main() -> int:
    dot = shutil.which("dot")
    if dot is None:
        print("Graphviz `dot` is not on PATH")
        return 1
    columns, edges, counts = read_graph()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([dot, "-Tpng", "-o", str(OUT)], input=dot_source(columns, edges),
                   text=True, check=True)
    sizes = ", ".join(f"{len(v)} {k.lower()}" for k, v in columns.items())
    print(f"wrote {OUT}: {sizes}; {len(edges)} edges")
    subprocess.run([dot, "-Tpdf", "-o", str(PIPELINE)], input=pipeline_source(counts),
                   text=True, check=True)
    print(f"wrote {PIPELINE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
