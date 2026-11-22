#!/usr/bin/env python3
"""Build a second knowledge graph that adds modern Solidity, beside the thesis graph.

The thesis graph is 99.2% Solidity 0.4/0.5, so the gas patterns that exist only on 0.8
have almost no real code to learn from (`gas.unchecked_increment` applied to 44
functions). This builds the same code layer over the thesis corpus *plus* modern files
(`scripts/disl_extract.py`), into its own index and its own Neo4j, because it cannot go
into the thesis graph: `corpus.assign_trust` computes reuse frequency (GUF) over the whole
corpus, so adding files rewrites every existing function's GUF and trust tier, and with
them what the demo retrieves.

    python scripts/kg_modern.py server start      # second Neo4j: bolt 7688, http 7475
    python scripts/kg_modern.py ingest            # Slither over the modern files only
    python scripts/kg_modern.py index             # union with the thesis functions, GUF, vectors
    python scripts/kg_modern.py graph             # code layer + pattern layer into 7688
    NEO4J_URI=bolt://localhost:7688 python scripts/kg_extend.py --work workdir/kg-modern bridge
    python scripts/kg_modern.py compare           # thesis graph against this one
    python scripts/kg_modern.py server stop

Nothing here writes to the thesis graph, `.kgindex` or `corpus/`. The thesis functions are
read from `.kgindex` as they are -- re-running Slither over 4,589 files to obtain what is
already on disk would only add a chance of a different answer.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

WORK = ROOT / "workdir" / "kg-modern"
MODERN = WORK / "corpus" / "disl"
INDEX = WORK / ".kgindex"
HOME = Path("/opt/homebrew/Cellar/neo4j/2026.07.1/libexec")
JAVA = Path("/opt/homebrew/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home")
SERVER = WORK / "neo4j"
BOLT, HTTP = 7688, 7475
URI = f"bolt://localhost:{BOLT}"


def _jsonl_write(path: Path, rows) -> int:
    n = 0
    with path.open("w") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")
            n += 1
    return n


def _minor(v: str | None) -> str:
    m = re.search(r"0\.(\d+)", v or "")
    return f"0.{m.group(1)}" if m else "unknown"


# ------------------------------------------------------------------ the second server

def _conf() -> Path:
    """A copy of the installed configuration with its own directories and ports.

    Authentication is off: the server binds to localhost only, holds no credentials and
    exists to be rebuilt, so a password would be one more secret on disk for nothing.
    """
    conf = SERVER / "conf"
    conf.mkdir(parents=True, exist_ok=True)
    for name in ("neo4j-admin.conf", "server-logs.xml", "user-logs.xml"):
        (conf / name).write_text((HOME / "conf" / name).read_text())
    lines = []
    for line in (HOME / "conf" / "neo4j.conf").read_text().splitlines():
        if line.startswith(("server.directories.", "server.bolt.listen_address",
                            "server.http.listen_address", "server.https.enabled",
                            "dbms.security.auth_enabled",
                            "server.memory.")) or "AlwaysPreTouch" in line:
            continue
        lines.append(line)
    for d in ("data", "logs", "run", "import"):
        (SERVER / d).mkdir(parents=True, exist_ok=True)
        lines.append(f"server.directories.{d}={SERVER / d}")
    lines += [f"server.bolt.listen_address=localhost:{BOLT}",
              f"server.http.listen_address=localhost:{HTTP}",
              "server.https.enabled=false",
              "dbms.security.auth_enabled=false",
              # An 8 GB laptop already running the thesis graph and a browser.
              "server.memory.heap.initial_size=512m",
              "server.memory.heap.max_size=1g",
              "server.memory.pagecache.size=512m"]
    (conf / "neo4j.conf").write_text("\n".join(lines) + "\n")
    return conf


def cmd_server(args) -> int:
    env = {**os.environ, "JAVA_HOME": str(JAVA), "NEO4J_HOME": str(HOME),
           "NEO4J_CONF": str(_conf() if args.action == "start" else SERVER / "conf")}
    out = subprocess.run([str(HOME / "bin" / "neo4j"), args.action], env=env,
                         capture_output=True, text=True, check=False)
    said = (out.stdout + out.stderr).strip()
    print(said.splitlines()[-1] if said else f"neo4j {args.action}: exit {out.returncode}")
    if args.action == "start" and out.returncode == 0:
        from neo4j import GraphDatabase
        for i in range(120):
            try:
                with GraphDatabase.driver(URI, auth=("neo4j", "unused")) as d:
                    d.verify_connectivity()
                print(f"second graph accepting connections on {URI} after {i}s")
                return 0
            except Exception:                                   # noqa: BLE001
                time.sleep(1)
        print("second graph did not come up in 120s")
        return 1
    return out.returncode


# ------------------------------------------------------------------ ingest / index

def cmd_ingest(args) -> int:
    from solsmith.kg.corpus import ingest_corpus

    t0 = time.time()
    contracts: list = []

    def tick(done, total, n):
        if done % 250 == 0 or done == total:
            print(f"  {done}/{total} files, {n} functions, {time.time() - t0:.0f}s", flush=True)

    docs, failures = ingest_corpus(MODERN, None, jobs=args.jobs, progress=tick,
                                   contracts_out=contracts)
    n_docs = _jsonl_write(WORK / "modern-docs.jsonl", (d.__dict__ for d in docs))
    n_con = _jsonl_write(WORK / "modern-contracts.jsonl", (c.__dict__ for c in contracts))
    errors = Counter(err.split(":")[0] for _, err in failures)
    (WORK / "modern-failures.json").write_text(json.dumps(
        [{"file": str(p), "error": e} for p, e in failures], indent=1))
    files = len({d.file for d in docs})
    print(f"{n_docs:,} functions and {n_con:,} contracts from {files:,} files; "
          f"{len(failures):,} files did not compile ({dict(errors.most_common(4))})")
    return 0


def _load_union():
    from solsmith.kg.corpus import ContractDoc, FunctionDoc, assign_trust

    def read(path, cls):
        return [cls(**json.loads(line)) for line in path.open() if line.strip()]

    thesis_docs = read(ROOT / ".kgindex" / "docs.jsonl", FunctionDoc)
    thesis_con = read(ROOT / ".kgindex" / "contracts.jsonl", ContractDoc)
    modern_docs = read(WORK / "modern-docs.jsonl", FunctionDoc)
    modern_con = read(WORK / "modern-contracts.jsonl", ContractDoc)
    docs = assign_trust(thesis_docs + modern_docs)      # GUF over the union, as it must be
    return docs, thesis_con + modern_con, len(thesis_docs)


def cmd_index(args) -> int:
    from solsmith.retrieval.rag import CodeIndex

    docs, contracts, n_thesis = _load_union()
    print(f"{len(docs):,} functions ({n_thesis:,} thesis + {len(docs) - n_thesis:,} modern), "
          f"{len(contracts):,} contracts, {len({d.clone for d in docs}):,} clone groups")
    index = CodeIndex.build(docs, encoder="tfidf", contracts=contracts)
    out = index.save(INDEX)
    print(f"{index.vectors.shape[0]:,} x {index.vectors.shape[1]} vectors -> {out}; "
          f"trust cut points High >= {index.guf_thresholds[0]}, Med >= {index.guf_thresholds[1]}")
    return 0


def cmd_graph(args) -> int:
    from solsmith.kg.corpus import graph_elements
    from solsmith.kg.store import GraphStore

    os.environ["NEO4J_URI"] = URI
    docs, contracts, _ = _load_union()
    nodes, edges = graph_elements(docs, contracts)
    store = GraphStore(uri=URI, user="neo4j", password="unused")
    store.init_schema()
    store.upsert_code_graph(nodes, edges)
    store.close()
    # The pattern layer, exactly as the thesis graph was seeded.
    env = {**os.environ, "NEO4J_URI": URI, "NEO4J_PASSWORD": "unused"}
    subprocess.run([sys.executable, str(ROOT / "scripts" / "build_kg.py"), "--init"],
                   env=env, check=True, cwd=ROOT)
    store = GraphStore(uri=URI, user="neo4j", password="unused")
    n, r = store.counts()
    store.close()
    print(f"second graph: {sum(n.values()):,} nodes, {sum(r.values()):,} edges")
    return 0


# ------------------------------------------------------------------ compare

def _profile(uri: str, password: str | None) -> dict:
    from solsmith.kg.store import GraphStore

    s = GraphStore(uri=uri, password=password) if password else GraphStore(uri=uri)
    out: dict = {}
    with s.session() as x:
        def q(cy):
            return [r.data() for r in x.run(cy)]
        out["contracts"] = Counter(_minor(r["v"]) for r in q("MATCH (c:Contract) RETURN c.solc AS v"))
        out["functions"] = Counter(_minor(r["v"]) for r in q("MATCH (f:Function) RETURN f.solc AS v"))
        out["applicable"] = {r["p"]: r["n"] for r in q(
            "MATCH (p:Pattern) OPTIONAL MATCH (f:Function)-[:APPLICABLE]->(p) "
            "RETURN p.id AS p, count(f) AS n")}
        out["applicable_modern"] = {r["p"]: r["n"] for r in q(
            "MATCH (p:Pattern) OPTIONAL MATCH (f:Function)-[:APPLICABLE]->(p) "
            "WHERE f.solc STARTS WITH '0.8' RETURN p.id AS p, count(f) AS n")}
    s.close()
    return out


def _retrieval_share(index_path: Path, fixtures: list[str]) -> dict:
    """For each 0.8 fixture, the compiler lines of the top-k exemplars retrieved."""
    from solsmith.kg.corpus import ingest_file
    from solsmith.retrieval.rag import CodeIndex

    index = CodeIndex.load(index_path)
    out = {}
    for fx in fixtures:
        targets, _ = ingest_file(ROOT / fx)
        lines: Counter = Counter()
        tops = []
        for t in targets:
            # The `solsmith retrieve` call, minus the graph: the exemplar ranking itself.
            hits = index.search(t.source, t.signature, final_k=3, exclude_ids=[t.id])
            for h in hits:
                lines[_minor(h.doc.solc)] += 1
            if hits:
                tops.append(f"{t.contract}.{t.signature} -> {hits[0].doc.contract}."
                            f"{hits[0].doc.signature} [{hits[0].doc.solc}]")
        out[fx] = {"lines": dict(lines), "top": tops[:3]}
    return out


def cmd_compare(args) -> int:
    pw = None
    old = _profile("bolt://localhost:7687", pw)
    new = _profile(URI, "unused")
    print("contracts by compiler line      thesis graph   with modern code")
    for k in sorted(set(old["contracts"]) | set(new["contracts"])):
        print(f"  {k:28s} {old['contracts'][k]:>12,}   {new['contracts'][k]:>14,}")
    print("functions by compiler line")
    for k in sorted(set(old["functions"]) | set(new["functions"])):
        print(f"  {k:28s} {old['functions'][k]:>12,}   {new['functions'][k]:>14,}")
    print("where each pattern applies (all code / 0.8 code only)")
    for p in sorted(new["applicable"], key=lambda k: -new["applicable"][k]):
        print(f"  {p:36s} {old['applicable'].get(p, 0):>7,} / {old['applicable_modern'].get(p, 0):<6,}"
              f"-> {new['applicable'][p]:>7,} / {new['applicable_modern'].get(p, 0):,}")
    fixtures = args.fixtures or ["fixtures/Vault.sol", "fixtures/Staking.sol",
                                 "fixtures/Packing.sol", "fixtures/Loops.sol",
                                 "fixtures/Roles.sol"]
    before = _retrieval_share(ROOT / ".kgindex", fixtures)
    after = _retrieval_share(INDEX, fixtures)
    print("top-3 exemplars retrieved for the 0.8 fixtures, by compiler line")
    for fx in fixtures:
        print(f"  {fx}")
        print(f"     thesis index: {before[fx]['lines']}")
        print(f"     with modern:  {after[fx]['lines']}")
        for a, b in zip(before[fx]["top"], after[fx]["top"]):
            print(f"       was {a}\n       now {b}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sv = sub.add_parser("server", help="start or stop the second Neo4j")
    sv.add_argument("action", choices=["start", "stop", "status"])
    sv.set_defaults(func=cmd_server)
    ig = sub.add_parser("ingest", help="Slither over the modern files only")
    ig.add_argument("--jobs", type=int, default=2)
    ig.set_defaults(func=cmd_ingest)
    sub.add_parser("index", help="union with the thesis functions; GUF; vectors"
                   ).set_defaults(func=cmd_index)
    sub.add_parser("graph", help="write the union into the second Neo4j"
                   ).set_defaults(func=cmd_graph)
    cp = sub.add_parser("compare", help="thesis graph against the modern one")
    cp.add_argument("fixtures", nargs="*")
    cp.set_defaults(func=cmd_compare)
    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
