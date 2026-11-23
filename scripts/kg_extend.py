#!/usr/bin/env python3
"""Widen the knowledge graph: join its two layers, and keep what the oracle decided.

The graph has two halves that never meet. The code layer is 97,013 real functions in
21,562 contracts; the pattern layer is 19 repair patterns, the 24 structural
preconditions that decide where each one applies, and 9 security properties. On
2026-11-20 not one edge joined them, so the graph could not answer the question it exists
for -- "where in real code does this pattern apply, and what happened when it was
tried?" -- and exemplars were chosen by text similarity alone.

This adds, and modifies no existing node or edge:

    (:Function)-[:SATISFIES]->(:Precondition)   the pipeline's own evaluators, per function
    (:Function)-[:LACKS]->(:SecurityProperty)   a witness detector for the property fired
    (:Function)-[:APPLICABLE]->(:Pattern)       every precondition the pattern REQUIRES holds
    (:Verdict)-[:ON]->(:Function | :Contract)   what the oracle decided in the campaign
    (:Verdict)-[:USED]->(:Pattern)              the patterns an accepted round applied
    (:Provenance {id: "kg-extend"})             what was loaded, from which code and files

LACKS rather than HOLDS: a function holds 8.9 of the 9 properties on average, so HOLDS
would be ~860,000 edges that mostly say nothing; the complement is the informative one.
It is a static finding, not a demonstrated exploit -- the oracle is what demonstrates.

Every query the pipeline makes names its labels and relationship types (the two untyped
ones only count relationships by type), so none of this can change a measurement, and no
file under the pipeline digest is touched. `remove` deletes exactly what `load` wrote.

    python scripts/kg_extend.py bridge     # ~40 min; writes workdir/kg-v2/bridge.jsonl only
    python scripts/kg_extend.py sidecar    # the LACKS layer beside .kgindex, for retrieval
    python scripts/kg_extend.py load       # writes the graph; idempotent
    python scripts/kg_extend.py report
    python scripts/kg_extend.py tour vuln.cei_reorder
    python scripts/kg_extend.py remove
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sys
import time
import warnings
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

OUT = ROOT / "workdir" / "kg-v2"
BRIDGE = OUT / "bridge.jsonl"
ARMS = {"rules": "rq1-smartbugs-deterministic.json", "llm": "rq1-smartbugs-llm.json"}
NEW_RELS = ("SATISFIES", "LACKS", "APPLICABLE")
BATCH = 2000

# The oracle's verdicts, by the reason strings `run_corpus` records. A patcher no-op, a
# patch that did not compile or a regressed test is a fact about the patcher, not about
# the code, so only what the oracle itself decided becomes knowledge.
OUTCOMES = {
    "equivalence: honest caller locked out": ("refuted", "lock-out"),
    "equivalence: benign divergence": ("refuted", "benign divergence"),
    "equivalence: exploit not closed": ("refuted", "vacuous"),
    "equivalence: actor blind (undecided)": ("undecided", "no actor could rob the original"),
    "equivalence: inconclusive": ("inconclusive", "no tier concluded"),
}

# SmartBugs' class label -> the property whose absence it describes. Used only by
# `report`, to check LACKS against labels written by people, not by Slither.
LABEL_PROPERTY = {
    "reentrancy": "reentrancy_safe",
    "arithmetic": "overflow_checked",
    "unchecked_low_level_calls": "return_checked",
    "access_control": "access_controlled",
    "bad_randomness": "no_weak_randomness",
    "time_manipulation": "no_weak_randomness",
}


# ------------------------------------------------------------------ parsing artefacts

def split_round(text: str) -> tuple[str, str]:
    """`"Wallet.f(uint256): rest"` -> `("Wallet.f(uint256)", "rest")`.

    Split on the FIRST `": "`. A signature never contains one, and the reason after it
    often does ("equivalence not established: mode=..."), so the last one is wrong.
    """
    key, sep, rest = text.partition(": ")
    return (key.strip(), rest.strip()) if sep else (text.strip(), "")


def split_key(key: str) -> tuple[str, str | None]:
    """`"Vault.ratio(uint256)"` -> `("Vault", "ratio(uint256)")`; contract scope -> None."""
    if key.endswith("<contract scope>"):
        return key[: -len("<contract scope>")].strip(), None
    contract, _, sig = key.partition(".")
    return contract, sig or None


def verdict_records(row: dict, arm: str) -> list[dict]:
    """The oracle-decided rounds of one artefact row, one record per round."""
    out: list[dict] = []
    accepted = row.get("accepted_patterns") or []
    tiers = row.get("tiers") or []
    for i, text in enumerate(accepted):
        key, pats = split_round(text)
        contract, sig = split_key(key)
        patterns = [p.strip() for p in pats.split(",") if p.strip()]
        out.append({
            "arm": arm, "file": row["path"], "contract": contract, "signature": sig,
            "outcome": "accepted", "reason": "",
            "tier": tiers[i] if len(tiers) == len(accepted) else None,
            "mode": "CONDITIONAL" if any(p.startswith("vuln.") for p in patterns) else "STRICT",
            "patterns": patterns, "detail": text,
        })
    details = row.get("reject_details") or []
    reasons = row.get("reject_reasons") or []
    if len(details) == len(reasons):
        for text, why in zip(details, reasons):
            if why not in OUTCOMES:
                continue
            key, rest = split_round(text)
            contract, sig = split_key(key)
            outcome, reason = OUTCOMES[why]
            out.append({
                "arm": arm, "file": row["path"], "contract": contract, "signature": sig,
                "outcome": outcome, "reason": reason, "tier": None, "mode": None,
                "patterns": [], "detail": rest[:500],
            })
    for n, r in enumerate(out):
        r["id"] = hashlib.sha1(
            f"{arm}|{r['file']}|{n}|{r['detail']}".encode()).hexdigest()[:16]
    return out


# ------------------------------------------------------------------ bridge (compute)

_PRE = _PROPS = None
_VERSION = re.compile(r"(\d+\.\d+\.\d+)")


def compiler_version(chosen: str | None, detected: str) -> str:
    """The version a function was compiled with, as the version-range evaluator reads it.

    Corpus ingest hands Slither a compiler *binary* -- `.../solc-0.4.26/solc-0.4.26` --
    because a 0.4 file will not compile on whatever `solc` is first on PATH. Fact
    extraction records the string it was given, so every function came back with a path
    for a version, `_ver_tuple` could not read it, and no corpus function satisfied a
    compiler-range precondition: the first load showed `explicit_overflow_check`, which
    the oracle proved in 156 rounds, applying to none of 87,000 functions on a 99%-0.4
    corpus. The binary names its version; that is the compiler that ran.
    """
    for candidate in (Path(chosen).name if chosen else "", detected or ""):
        m = _VERSION.search(candidate)
        if m:
            return m.group(1)
    return ""


def _bridge_one(rel: str) -> dict:
    """One corpus file through the pipeline's own fact extractor. Runs in a worker."""
    global _PRE, _PROPS
    logging.disable(logging.CRITICAL)
    warnings.filterwarnings("ignore")
    from solsmith.kg.corpus import solc_for_pragma
    from solsmith.kg.facts import extract_facts
    from solsmith.kg.patterns import load_preconditions, load_security_properties
    from solsmith.retrieval.constraints import active_preconditions

    if _PRE is None:
        _PRE = load_preconditions()
        _PROPS = sorted(s.id for s in load_security_properties())
    path = ROOT / rel
    t0 = time.time()
    try:
        solc = solc_for_pragma(path.read_text(errors="replace"))
        res = extract_facts(path, str(solc) if solc else None)
    except Exception as exc:                                      # noqa: BLE001
        return {"file": rel, "error": f"{type(exc).__name__}: {str(exc)[:300]}",
                "seconds": round(time.time() - t0, 2)}
    version = compiler_version(str(solc) if solc else None, res.solc_version)
    fns = []
    for key, fx in res.facts.items():
        fx.solc_version = version
        contract, sig = split_key(key)
        fns.append({"contract": contract, "signature": sig,
                    "satisfies": sorted(active_preconditions(_PRE, fx)),
                    "lacks": sorted(set(_PROPS) - set(fx.holds_properties))})
    return {"file": rel, "solc": version, "functions": fns,
            "seconds": round(time.time() - t0, 2)}


def cmd_bridge(args) -> int:
    from multiprocessing import get_context

    from solsmith.eval.provenance import pipeline_digest
    from solsmith.kg.store import GraphStore

    OUT.mkdir(parents=True, exist_ok=True)
    s = GraphStore()
    with s.session() as sess:
        files = sorted(r["f"] for r in sess.run(
            "MATCH (f:Function) WHERE f.file IS NOT NULL RETURN DISTINCT f.file AS f"))
    s.close()
    done = set()
    if BRIDGE.exists() and not args.restart:
        done = {json.loads(line)["file"] for line in BRIDGE.open() if line.strip()}
    todo = [f for f in files if f not in done][: args.limit or None]
    meta = {"pipeline": pipeline_digest(), "files_in_graph": len(files),
            "started": time.strftime("%Y-%m-%d %H:%M:%S"), "workers": args.workers}
    (OUT / "bridge.meta.json").write_text(json.dumps(meta, indent=1))
    print(f"{len(files)} files in the code layer, {len(done)} already done, "
          f"{len(todo)} to go, {args.workers} workers", flush=True)
    t0 = time.time()
    mode = "w" if args.restart else "a"
    with BRIDGE.open(mode) as fh, get_context("spawn").Pool(
            args.workers, maxtasksperchild=200) as pool:
        for n, rec in enumerate(pool.imap_unordered(_bridge_one, todo, chunksize=4), 1):
            fh.write(json.dumps(rec) + "\n")
            if n % 100 == 0 or n == len(todo):
                fh.flush()
                rate = n / (time.time() - t0)
                print(f"  {n}/{len(todo)}  {rate:.1f} files/s  "
                      f"eta {(len(todo) - n) / rate / 60:.0f} min", flush=True)
    return 0


# ------------------------------------------------------------------ index sidecar

def sidecar_rows(bridge_rows, docs) -> dict[str, list[str]]:
    """Indexed function id -> the properties it lacks, for every function the bridge saw.

    Joined on (file, declaring contract, signature), which both sides key by: the index
    walks `functions_declared`, the bridge `FactExtraction.facts`. A file the bridge could
    not analyse contributes nothing, so its functions stay *unknown* to the retriever
    rather than reading as clean.
    """
    lacks: dict[tuple[str, str, str], list[str]] = {}
    for row in bridge_rows:
        for fn in row.get("functions", []):
            lacks[(row["file"], fn["contract"], fn["signature"])] = fn["lacks"]
    out: dict[str, list[str]] = {}
    for d in docs:
        hit = lacks.get((d["file"], d["contract"], d["signature"]))
        if hit is not None:
            out[d["id"]] = hit
    return out


def cmd_sidecar(args) -> int:
    """Write what each indexed function lacks beside the index, for exemplar ranking.

    The retriever reads files, not the graph -- corpus arms run without Neo4j -- so the
    LACKS layer reaches it as `<index>/properties.jsonl`. Adding a file the thesis
    pipeline does not read changes nothing it measured: `CodeIndex.load` on `main`
    ignores it, and no digest covers the index directory.
    """
    from solsmith.retrieval.rag import PROPERTIES_FILE, write_properties

    index = args.index if args.index.is_absolute() else ROOT / args.index
    if not BRIDGE.exists():
        print(f"no bridge at {BRIDGE}: run `bridge` first", file=sys.stderr)
        return 1
    if not (index / "docs.jsonl").exists():
        print(f"no index at {index}", file=sys.stderr)
        return 1
    bridge_rows = [json.loads(line) for line in BRIDGE.open() if line.strip()]
    n_docs = 0

    def docs():
        nonlocal n_docs
        with (index / "docs.jsonl").open() as fh:
            for line in fh:
                if line.strip():
                    n_docs += 1
                    d = json.loads(line)
                    yield {k: d[k] for k in ("id", "file", "contract", "signature")}

    rows = sidecar_rows(bridge_rows, docs())
    write_properties(index, rows)
    flagged = sum(1 for v in rows.values() if v)
    print(f"{len(rows):,} of {n_docs:,} indexed functions known "
          f"({n_docs - len(rows):,} unknown: their file was not analysed); "
          f"{flagged:,} lack at least one property -> {index / PROPERTIES_FILE}")
    return 0


# ------------------------------------------------------------------ load / remove

def _lookup(sess) -> tuple[dict, dict]:
    fn, ct = {}, {}
    for r in sess.run("MATCH (f:Function) RETURN f.file AS file, f.contract AS c, "
                      "f.signature AS s, f.id AS id"):
        fn[(r["file"], r["c"], r["s"])] = r["id"]
    for r in sess.run("MATCH (c:Contract) RETURN c.file AS file, c.name AS n, c.id AS id"):
        ct[(r["file"], r["n"])] = r["id"]
    return fn, ct


def _batched(sess, cypher: str, rows: list[dict]) -> None:
    for i in range(0, len(rows), BATCH):
        sess.run(cypher, rows=rows[i: i + BATCH]).consume()


def cmd_load(args) -> int:
    from solsmith.eval.provenance import pipeline_digest
    from solsmith.kg.store import GraphStore

    s = GraphStore()
    with s.session() as sess:
        fn, ct = _lookup(sess)
        stats: Counter = Counter()

        if BRIDGE.exists():
            # A pattern applies where every precondition it REQUIRES is satisfied: stage
            # S1 of the retriever, read from the graph's own REQUIRES edges so the two
            # cannot disagree. A pattern that requires nothing would apply everywhere and
            # say nothing, so it gets no edges. Computed here rather than in Cypher: a
            # single query aggregating ~1M (pattern, function) rows does not fit a small
            # heap, and the sets are already in memory.
            requires = {r["p"]: set(r["req"]) for r in sess.run(
                "MATCH (p:Pattern)-[:REQUIRES]->(c:Precondition) "
                "RETURN p.id AS p, collect(c.id) AS req")}
            sat, lacks, appl = [], [], []
            for line in BRIDGE.open():
                rec = json.loads(line)
                if "error" in rec:
                    stats["bridge files failed"] += 1
                    continue
                stats["bridge files"] += 1
                for f in rec["functions"]:
                    fid = fn.get((rec["file"], f["contract"], f["signature"]))
                    if fid is None:
                        stats["functions not in the code layer"] += 1
                        continue
                    stats["functions joined"] += 1
                    have = set(f["satisfies"])
                    sat += [{"f": fid, "c": c} for c in f["satisfies"]]
                    lacks += [{"f": fid, "p": p} for p in f["lacks"]]
                    appl += [{"f": fid, "p": pid} for pid, req in requires.items()
                             if req <= have]
            _batched(sess, "UNWIND $rows AS r MATCH (f:Function {id: r.f}) "
                           "MATCH (c:Precondition {id: r.c}) MERGE (f)-[:SATISFIES]->(c)", sat)
            _batched(sess, "UNWIND $rows AS r MATCH (f:Function {id: r.f}) "
                           "MATCH (p:SecurityProperty {id: r.p}) MERGE (f)-[:LACKS]->(p)", lacks)
            _batched(sess, "UNWIND $rows AS r MATCH (f:Function {id: r.f}) "
                           "MATCH (p:Pattern {id: r.p}) MERGE (f)-[:APPLICABLE]->(p)", appl)
        else:
            print(f"no {BRIDGE.relative_to(ROOT)}: run `bridge` first; loading verdicts only")

        verdicts = []
        for arm, artefact in ARMS.items():
            path = ROOT / artefact
            if not path.exists():
                continue
            d = json.loads(path.read_text())
            digest = (d.get("run") or {}).get("pipeline_digest", "")
            for row in d["rows"]:
                for v in verdict_records(row, arm):
                    target = (fn.get((v["file"], v["contract"], v["signature"]))
                              if v["signature"] else ct.get((v["file"], v["contract"])))
                    if target is None:
                        stats["verdicts with no node to attach to"] += 1
                        continue
                    stats[f"verdicts {arm} {v['outcome']}"] += 1
                    verdicts.append({**v, "target": target, "artefact": artefact,
                                     "pipeline": digest})
        _batched(sess, """
            UNWIND $rows AS r
            MERGE (v:Verdict {id: r.id})
            SET v.arm = r.arm, v.outcome = r.outcome, v.reason = r.reason, v.tier = r.tier,
                v.mode = r.mode, v.detail = r.detail, v.artefact = r.artefact,
                v.pipeline = r.pipeline, v.file = r.file
            WITH v, r
            OPTIONAL MATCH (f:Function {id: r.target})
            OPTIONAL MATCH (c:Contract {id: r.target})
            FOREACH (_ IN CASE WHEN f IS NULL THEN [] ELSE [1] END | MERGE (v)-[:ON]->(f))
            FOREACH (_ IN CASE WHEN c IS NULL THEN [] ELSE [1] END | MERGE (v)-[:ON]->(c))
            WITH v, r
            UNWIND (CASE WHEN size(r.patterns) = 0 THEN [null] ELSE r.patterns END) AS pid
            OPTIONAL MATCH (p:Pattern {id: pid})
            FOREACH (_ IN CASE WHEN p IS NULL THEN [] ELSE [1] END | MERGE (v)-[:USED]->(p))
            """, verdicts)
        meta = {}
        if (OUT / "bridge.meta.json").exists():
            meta = json.loads((OUT / "bridge.meta.json").read_text())
        sess.run("""MERGE (x:Provenance {id: 'kg-extend'})
                    SET x.loaded = $when, x.loader_pipeline = $pipe,
                        x.bridge_pipeline = $bpipe, x.artefacts = $arts""",
                 when=time.strftime("%Y-%m-%d %H:%M:%S"), pipe=pipeline_digest(),
                 bpipe=meta.get("pipeline", ""), arts=list(ARMS.values())).consume()
    s.close()
    for what, count in sorted(stats.items()):
        print(f"  {what:40s} {count:>8,}")
    return cmd_report(args)


def cmd_remove(args) -> int:
    from solsmith.kg.store import GraphStore

    s = GraphStore()
    with s.session() as sess:
        for rel in NEW_RELS:
            n = sess.run(f"MATCH ()-[r:{rel}]->() CALL (r) {{ DELETE r }} "
                         f"IN TRANSACTIONS OF 20000 ROWS RETURN count(*) AS n").single()["n"]
            print(f"  removed {n:>8,} {rel}")
        for label in ("Verdict", "Provenance"):
            n = sess.run(f"MATCH (x:{label}) WITH x, x.id AS id DETACH DELETE x "
                         f"RETURN count(id) AS n").single()["n"]
            print(f"  removed {n:>8,} {label}")
    s.close()
    return 0


# ------------------------------------------------------------------ report

def cmd_report(args) -> int:
    from solsmith.kg.store import GraphStore

    s = GraphStore()
    with s.session() as sess:
        def q(cy, **kw):
            return [r.data() for r in sess.run(cy, **kw)]

        print("\n── the bridge between the layers ──")
        for rel in NEW_RELS + ("ON", "USED"):
            n = q(f"MATCH ()-[r:{rel}]->() RETURN count(r) AS n")[0]["n"]
            print(f"  {rel:12s} {n:>9,}")
        # Two plain counts. Written as one query with a `count { ... }` beside an
        # aggregate, the subquery is uncorrelated but still runs once per function row:
        # 97,013 full scans, which is how the first run of this report hung for ten
        # minutes after the load itself had finished in two.
        everything = q("MATCH (f:Function) RETURN count(f) AS n")[0]["n"]
        joined = q("MATCH (f:Function) WHERE EXISTS { (f)-[:SATISFIES]->() } "
                   "RETURN count(f) AS n")[0]["n"]
        print(f"  functions joined to the pattern layer: {joined:,} of {everything:,}")

        print("\n── where each pattern applies in real code ──")
        rows = q("""MATCH (p:Pattern)
                    OPTIONAL MATCH (f:Function)-[:APPLICABLE]->(p)
                    WITH p, count(f) AS n
                    OPTIONAL MATCH (v:Verdict {outcome: 'accepted'})-[:USED]->(p)
                    RETURN p.id AS p, n, count(DISTINCT v) AS proven ORDER BY n DESC""")
        for r in rows:
            print(f"  {r['p']:36s} applies to {r['n']:>7,} functions   "
                  f"proven by the oracle in {r['proven']:>3} rounds")

        print("\n── LACKS against SmartBugs' labels, per file ──")
        # SmartBugs labels a *file* (its directory), and every function in it inherits the
        # label, so a per-function rate mostly counts the file's innocent functions. The
        # fair question is per file: does the analyser flag any function in it?
        files: dict = {}
        for r in q("MATCH (f:Function) WHERE f.label <> '' AND EXISTS { (f)-[:SATISFIES]->() } "
                   "OPTIONAL MATCH (f)-[:LACKS]->(p:SecurityProperty) "
                   "RETURN f.file AS file, f.label AS label, collect(p.id) AS lacks"):
            entry = files.setdefault(r["file"], {"label": r["label"], "lacks": set()})
            entry["lacks"].update(r["lacks"])
        for label, prop in LABEL_PROPERTY.items():
            mine = [e for e in files.values() if e["label"] == label]
            if mine:
                hit = sum(prop in e["lacks"] for e in mine)
                print(f"  {label:26s} {hit:>3}/{len(mine):<3} files flag {prop}")
        # A witness that is not a Slither detector can never fire, so its property can
        # never be seen to fail -- statically. Only the oracle's actors can show it.
        from slither.detectors import all_detectors

        from solsmith.kg.patterns import load_security_properties

        have = {getattr(all_detectors, n).ARGUMENT for n in dir(all_detectors)
                if isinstance(getattr(all_detectors, n), type)
                and hasattr(getattr(all_detectors, n), "ARGUMENT")}
        for sp in load_security_properties():
            gone = [d for d in sp.witness_detectors if d not in have]
            if gone:
                print(f"  note: {sp.id}'s witness {', '.join(gone)} is not a Slither "
                      f"detector, so LACKS {sp.id} rests on "
                      f"{', '.join(d for d in sp.witness_detectors if d in have) or 'nothing'}")

        print("\n── what the oracle decided, kept as knowledge ──")
        for r in q("MATCH (v:Verdict) RETURN v.arm AS arm, v.outcome AS o, "
                   "coalesce(v.reason, '') AS why, count(*) AS n ORDER BY arm, o, n DESC"):
            print(f"  {r['arm']:6s} {r['o']:12s} {r['why']:34s} {r['n']:>5}")
    s.close()
    return 0


def cmd_tour(args) -> int:
    """One pattern, end to end: where it applies, where it is needed, what was proven.

    The query the graph could not answer before the bridge. Every line below is one
    traversal that crosses from the pattern layer into real code, or back.
    """
    from solsmith.kg.store import GraphStore

    s = GraphStore()
    with s.session() as sess:
        def q(cy, **kw):
            return [r.data() for r in sess.run(cy, **kw)]

        p = q("""MATCH (p:Pattern {id: $pid})
                 OPTIONAL MATCH (p)-[:REQUIRES]->(c:Precondition)
                 WITH p, collect(c.id) AS req
                 OPTIONAL MATCH (p)-[:ESTABLISHES]->(e:SecurityProperty)
                 RETURN p.name AS name, p.family AS family, p.equivalence_mode AS mode,
                        req, collect(e.id) AS est""", pid=args.pattern)
        if not p:
            known = ", ".join(r["id"] for r in q("MATCH (p:Pattern) RETURN p.id AS id ORDER BY id"))
            print(f"no pattern {args.pattern!r}; the graph has: {known}")
            s.close()
            return 1
        p = p[0]
        applies = q("MATCH (f:Function)-[:APPLICABLE]->(:Pattern {id: $pid}) RETURN count(f) AS n",
                    pid=args.pattern)[0]["n"]
        print(f"\n{args.pattern} -- {p['name']}  ({p['family']}, {p['mode']})")
        print(f"  applies where   {', '.join(p['req']) or '(no structural requirement)'}")
        if p["est"]:
            print(f"  establishes     {', '.join(p['est'])}")
        print(f"  in real code    {applies:,} functions satisfy every precondition")
        targets_where = "WHERE true"
        if p["est"]:
            need = q("""MATCH (f:Function)-[:APPLICABLE]->(:Pattern {id: $pid})
                        WHERE EXISTS { (f)-[:LACKS]->(sp:SecurityProperty) WHERE sp.id IN $est }
                        RETURN count(f) AS n""", pid=args.pattern, est=p["est"])[0]["n"]
            print(f"                  {need:,} of them Slither flags as lacking "
                  f"{' or '.join(p['est'])} -- the functions a repair is for")
            targets_where = ("WHERE EXISTS { (f)-[:LACKS]->(sp:SecurityProperty) "
                             "WHERE sp.id IN $est }")
        proven = q("""MATCH (v:Verdict {outcome: 'accepted'})-[:USED]->(:Pattern {id: $pid})
                      RETURN v.arm AS arm, v.tier AS tier, count(*) AS n""", pid=args.pattern)
        if proven:
            total = sum(r["n"] for r in proven)
            by = ", ".join(f"{r['arm']} {r['tier'] or '?'} {r['n']}" for r in proven)
            print(f"  the oracle      accepted it in {total} rounds  ({by})")
        else:
            print("  the oracle      has never accepted a round that used it")
        other = q("""MATCH (v:Verdict)-[:ON]->(f:Function)-[:APPLICABLE]->(:Pattern {id: $pid})
                     WHERE v.outcome <> 'accepted'
                     RETURN v.outcome AS o, v.reason AS why, count(*) AS n
                     ORDER BY n DESC""", pid=args.pattern)
        if other:
            print("                  on functions where it applies, other patches were "
                  + ", ".join(f"{r['o']} ({r['why']}) {r['n']}" for r in other))
        rows = q(f"""MATCH (f:Function)-[:APPLICABLE]->(:Pattern {{id: $pid}})
                     {targets_where}
                     OPTIONAL MATCH (v:Verdict)-[:ON]->(f)
                     RETURN f.contract AS c, f.signature AS sig, f.guf AS guf, f.file AS file,
                            collect(DISTINCT v.arm + ' ' + v.outcome) AS seen
                     ORDER BY size(seen) DESC, f.guf DESC LIMIT $k""",
                 pid=args.pattern, est=p["est"], k=args.top)
        if rows:
            print("  real examples (oracle-tested first, then most reused):")
            for r in rows:
                seen = f"  [{'; '.join(r['seen'])}]" if r["seen"] else ""
                name = f"{r['c']}.{r['sig']}"
                name = name if len(name) <= 44 else name[:43] + "~"
                print(f"      {name:<44} seen {r['guf'] or 0:>4}x  "
                      f"{Path(r['file']).parent.name}/{Path(r['file']).name[:14]}{seen}")
    s.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    global OUT, BRIDGE
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--work", type=Path, default=OUT,
                    help="where the bridge file lives; one per graph (default workdir/kg-v2). "
                         "The graph itself is chosen by NEO4J_URI, as everywhere else")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("bridge", help="evaluate every corpus function; writes a file only")
    b.add_argument("--workers", type=int, default=max(1, min(2, (os.cpu_count() or 2) // 4)))
    b.add_argument("--limit", type=int, default=0)
    b.add_argument("--restart", action="store_true", help="discard a partial run")
    b.set_defaults(func=cmd_bridge)
    sc = sub.add_parser("sidecar", help="write what each indexed function lacks beside "
                        "the code index, for pattern-aware exemplar ranking")
    sc.add_argument("--index", type=Path, default=Path(".kgindex"))
    sc.set_defaults(func=cmd_sidecar)
    sub.add_parser("load", help="write the bridge and the verdicts into Neo4j"
                   ).set_defaults(func=cmd_load)
    sub.add_parser("report", help="what the new layers say").set_defaults(func=cmd_report)
    t = sub.add_parser("tour", help="one pattern end to end, across both layers")
    t.add_argument("pattern", nargs="?", default="vuln.cei_reorder")
    t.add_argument("--top", type=int, default=5)
    t.set_defaults(func=cmd_tour)
    sub.add_parser("remove", help="delete exactly what `load` wrote"
                   ).set_defaults(func=cmd_remove)
    args = ap.parse_args(argv)
    OUT = args.work if args.work.is_absolute() else ROOT / args.work
    BRIDGE = OUT / "bridge.jsonl"
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
