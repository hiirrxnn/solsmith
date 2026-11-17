"""SolSmith command line.

    solsmith analyse  <file.sol>            per-function facts, candidates, exclusions, plan
    solsmith frontier <file.sol> --fn NAME  sweep alpha and show how the plan shifts
    solsmith patterns                       dump the pattern library and its edges
    solsmith index    --corpus DIR          build the code KG + vector index (KG-RAG)
    solsmith retrieve <file.sol> --fn NAME  retrieve repair exemplars for a function
    solsmith optimise <file.sol> -o OUT     end to end: KG-guided patch + verified output
    solsmith serve                          browser interface for the above

`analyse` needs only Slither and a solc. No database, no LLM, no API key. That is
deliberate: constrained retrieval is a static, deterministic, inspectable step, and being
able to demonstrate it in isolation is what lets the applicability filter be evaluated on
its own before any model is involved.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .paths import ESS_PRIORS, KG_INDEX

# ─────────────────────────────────────────────────────────────── output helpers

_COLOR = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None


def _c(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _COLOR else text


BOLD = lambda s: _c(s, "1")
DIM = lambda s: _c(s, "2")
RED = lambda s: _c(s, "31")
GREEN = lambda s: _c(s, "32")
YELLOW = lambda s: _c(s, "33")
CYAN = lambda s: _c(s, "36")


def rule(title: str = "", width: int = 78) -> None:
    if title:
        pad = max(0, width - len(title) - 3)
        print(f"{DIM('─' * 2)} {BOLD(title)} {DIM('─' * pad)}")
    else:
        print(DIM("─" * width))


# ─────────────────────────────────────────────────────────────── analyse

def _load_priors(args):
    """Measured ESS seed priors, if a calibration file is available.

    Without them every gas pattern scores 0 on a fresh graph and the planner picks
    repairs at every alpha -- see scripts/calibrate_ess.py.
    """
    from solsmith.kg.priors import DEFAULT_PATH, PriorSet

    path = Path(getattr(args, "priors", None) or DEFAULT_PATH)
    return PriorSet.load(path) if path.exists() else None


def _load_engine():
    from solsmith.kg.patterns import load_patterns, load_preconditions
    from solsmith.retrieval.planner import PatchPlanner
    from solsmith.retrieval.retriever import ConstrainedRetriever
    return load_patterns(), load_preconditions(), ConstrainedRetriever, PatchPlanner


def cmd_analyse(args) -> int:
    from solsmith.kg.facts import extract_facts

    patterns, preconds, Retriever, Planner = _load_engine()
    store = None
    if args.neo4j:
        from solsmith.kg.store import GraphStore
        store = GraphStore()


    result = extract_facts(args.target, args.solc,
                           manifest_flags=args.manifest_flag or ())
    retriever = Retriever(store, patterns, preconds, priors=_load_priors(args))
    planner = Planner(alpha=args.alpha, beta=args.beta)

    report: dict = {"target": str(args.target), "solc": result.solc_version,
                    "contracts": result.contracts, "functions": {}}

    print()
    rule(f"{Path(args.target).name}   solc {result.solc_version}   "
         f"{len(result.findings)} findings   α={args.alpha} β={args.beta}")

    # ---- contract-scoped patterns: declaration rewrites, planned once -------------
    for contract in result.contracts:
        scoped = result.for_contract(contract)
        if not scoped:
            continue
        cr = retriever.retrieve_contract(scoped, top_k=args.top_k)
        cplan = planner.plan(cr)
        print(f"\n{BOLD(contract)} {DIM('(contract scope — declaration rewrites)')}")
        if cr.candidates:
            for c in cr.candidates:
                fam = c.pattern.family.value
                tag = CYAN(fam) if fam == "GAS" else YELLOW(fam)
                print(f"      {c.score:+.3f}  {tag:<14} {c.pattern.id:<34} {DIM(c.rationale)}")
            print(f"  {BOLD('plan')}      objective={cplan.objective:+.3f}  "
                  f"oracle={cplan.equivalence_mode.value}")
            for pid in cplan.pattern_ids:
                print(f"      → {pid}")
        else:
            print(f"      {DIM('(none applicable)')}")
        if args.verbose and cr.excluded:
            for pid, why in sorted(cr.excluded.items()):
                print(f"      {DIM('excluded')}  {pid:<34} {DIM(why)}")
        report["functions"][f"{contract} <contract>"] = {
            "candidates": [{"id": c.pattern.id, "score": round(c.score, 4)}
                           for c in cr.candidates],
            "excluded": cr.excluded,
            "plan": {"patterns": cplan.pattern_ids,
                     "objective": round(cplan.objective, 4),
                     "equivalence_mode": cplan.equivalence_mode.value},
        }

    # ---- function-scoped patterns --------------------------------------------------
    for key, facts in result.facts.items():
        if args.fn and args.fn not in key:
            continue
        retrieval = retriever.retrieve(facts, top_k=args.top_k)
        plan = planner.plan(retrieval)

        print(f"\n{BOLD(key)}   {DIM(f'{facts.visibility}')}")

        interesting = {k: v for k, v in facts.__dict__.items()
                       if k not in ("fid", "signature", "visibility", "solc_version",
                                    "holds_properties", "manifest_flags")
                       and v not in (None, [], {}, 0, False, "")}
        if interesting:
            print(f"  {DIM('facts')}     " + ", ".join(f"{k}={v}" for k, v in interesting.items()))
        print(f"  {DIM('holds')}     " + (", ".join(sorted(facts.holds_properties)) or DIM("(none)")))

        if retrieval.candidates:
            print(f"  {GREEN('candidates')}")
            for c in retrieval.candidates:
                fam = c.pattern.family.value
                tag = CYAN(fam) if fam == "GAS" else YELLOW(fam)
                print(f"      {c.score:+.3f}  {tag:<14} {c.pattern.id:<34} {DIM(c.rationale)}")
        else:
            print(f"  {DIM('candidates  (none applicable)')}")

        if args.verbose and retrieval.excluded:
            print(f"  {RED('excluded')}")
            for pid, why in sorted(retrieval.excluded.items()):
                mark = RED("safety ") if "endanger" in why else DIM("precond")
                print(f"      {mark}  {pid:<34} {DIM(why)}")

        if plan.patches:
            mode = plan.equivalence_mode.value
            mode_str = YELLOW(mode) if mode == "CONDITIONAL" else CYAN(mode)
            print(f"  {BOLD('plan')}      objective={plan.objective:+.3f}  oracle={mode_str}")
            for pid in plan.pattern_ids:
                print(f"      → {pid}")
            for note in plan.notes:
                print(f"      {DIM(note)}")
        else:
            print(f"  {DIM('plan        (empty)')}")

        report["functions"][key] = {
            "facts": {k: (sorted(v) if isinstance(v, set) else v)
                      for k, v in facts.__dict__.items()},
            "candidates": [{"id": c.pattern.id, "family": c.pattern.family.value,
                            "score": round(c.score, 4)} for c in retrieval.candidates],
            "excluded": retrieval.excluded,
            "plan": {"patterns": plan.pattern_ids,
                     "objective": round(plan.objective, 4),
                     "equivalence_mode": plan.equivalence_mode.value},
        }

    print()
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=2, default=str))
        print(DIM(f"wrote {args.json}"))
    if store:
        store.close()
    return 0


# ─────────────────────────────────────────────────────────────── frontier

def cmd_frontier(args) -> int:
    from solsmith.kg.facts import extract_facts

    patterns, preconds, Retriever, Planner = _load_engine()
    result = extract_facts(args.target, args.solc)
    retriever = Retriever(None, patterns, preconds, priors=_load_priors(args))

    matches = [k for k in result.facts if args.fn in k] if args.fn else list(result.facts)
    if not matches:
        print(f"no function matching {args.fn!r}", file=sys.stderr)
        return 1

    for key in matches:
        retrieval = retriever.retrieve(result.facts[key], top_k=args.top_k)
        if not retrieval.candidates:
            continue
        print()
        rule(f"{key}   gas ↔ security frontier")
        print(f"  {DIM('α (gas weight)   objective   oracle        plan')}")
        for alpha, plan in Planner().pareto_frontier(retrieval, steps=args.steps):
            ids = ", ".join(p.split(".", 1)[1] for p in plan.pattern_ids) or DIM("(empty)")
            mode = plan.equivalence_mode.value
            print(f"  {alpha:>4.1f}             {plan.objective:+.3f}     {mode:<12}  {ids}")
    print()
    return 0


# ─────────────────────────────────────────────────────────────── patterns

def cmd_patterns(args) -> int:
    from solsmith.kg.patterns import (
        load_patterns,
        load_preconditions,
        load_security_properties,
        validate,
    )

    patterns = load_patterns()
    preconds = load_preconditions()
    props = load_security_properties()

    errs = validate(patterns, preconds, props)
    print()
    rule(f"pattern library — {len(patterns)} patterns, {len(preconds)} preconditions, "
         f"{len(props)} properties")
    if errs:
        print(RED("  VALIDATION ERRORS"))
        for e in errs:
            print(f"    - {e}")
        return 1
    print(GREEN("  referential integrity OK"))

    for fam in ("GAS", "VULN"):
        print(f"\n{BOLD(fam)}")
        for p in patterns:
            if p.family.value != fam:
                continue
            print(f"  {p.id:<34} {DIM(p.equivalence_mode.value)} {DIM(p.scope.value.lower())}")
            if p.requires:
                print(f"      requires      {', '.join(p.requires)}")
            for gv in p.may_violate:
                guard = f" when {', '.join(gv.when)}" if gv.when else " (always)"
                print(f"      {RED('may violate')}   {gv.property}{DIM(guard)}")
            if p.establishes:
                print(f"      {GREEN('establishes')}   {', '.join(p.establishes)}")
            if p.conflicts_with:
                print(f"      {RED('conflicts')}     {', '.join(p.conflicts_with)}")
            if p.enables:
                print(f"      {GREEN('enables')}       {', '.join(p.enables)}")
            if p.subsumes:
                print(f"      subsumes      {', '.join(p.subsumes)}")
    print()
    return 0


# ─────────────────────────────────────────────────────────────── code KG / RAG

def cmd_index(args) -> int:
    """Build the code layer: Slither triples, clone groups, GUF, embeddings.

    Follows SCPatcher sec 3.1. Neo4j is optional -- the on-disk index is sufficient for
    retrieval, and requiring a database to answer a k-NN query would make the component
    impossible to evaluate on its own.
    """
    from solsmith.kg.corpus import ingest_corpus
    from solsmith.retrieval.rag import CodeIndex

    rule(f"ingest {args.corpus}")
    def _tick(done, total, n_docs):
        if done % 250 == 0 or done == total:
            print(f"  {done}/{total} files, {n_docs} functions", flush=True)

    contracts: list = []
    docs, failures = ingest_corpus(args.corpus, args.solc, limit=args.limit,
                                   jobs=args.jobs, progress=_tick,
                                   contracts_out=contracts)
    if not docs:
        print(RED("no functions extracted -- is the corpus path right?"), file=sys.stderr)
        return 1

    n_files = len({d.file for d in docs})
    clones = {d.clone for d in docs}
    print(f"  {len(contracts)} contracts, {len(docs)} functions from {n_files} files "
          f"({len(failures)} files skipped)")
    print(f"  {len(clones)} clone groups, "
          f"max GUF {max(d.guf for d in docs)}")
    if failures and args.verbose:
        for path, err in failures[:20]:
            print(DIM(f"    skip {path}: {err}"))

    rule(f"encode [{args.encoder}]")
    index = CodeIndex.build(docs, encoder=args.encoder, contracts=contracts)
    out = index.save(args.out)
    print(f"  {index.vectors.shape[0]} x {index.vectors.shape[1]} vectors → {out}")
    print(f"  trust cut points: High >= {index.guf_thresholds[0]}, "
          f"Med >= {index.guf_thresholds[1]}")

    if args.neo4j:
        from collections import Counter

        from solsmith.kg.corpus import graph_elements
        from solsmith.kg.store import GraphStore

        rule("neo4j")
        nodes, edges = graph_elements(docs, contracts)
        by_label = Counter(n["__label"] for n in nodes)
        by_rel = Counter(e["rel"] for e in edges)
        print("  writing  " + ", ".join(f"{k} {v}" for k, v in by_label.most_common()))
        print("           " + ", ".join(f"{k} {v}" for k, v in by_rel.most_common()))
        store = GraphStore()
        store.init_schema()          # the uniqueness constraints the loader indexes on
        if args.reload:
            store.drop_code_layer()
        store.upsert_code_graph(nodes, edges)
        db_nodes, db_rels = store.counts()
        store.close()
        print(f"\n  {BOLD('nodes')}  {sum(db_nodes.values()):,}   "
              + ", ".join(f"{k} {v:,}" for k, v in db_nodes.items()))
        print(f"  {BOLD('edges')}  {sum(db_rels.values()):,}   "
              + ", ".join(f"{k} {v:,}" for k, v in db_rels.items()))
    print()
    return 0


def cmd_retrieve(args) -> int:
    """KG-RAG: retrieve repair exemplars for each function of a target contract."""
    from solsmith.kg.corpus import ingest_file
    from solsmith.retrieval.rag import CodeIndex, render_references

    store = None
    if args.neo4j:
        from solsmith.kg.store import GraphStore
        store = GraphStore()

    index = CodeIndex.load(args.index)
    targets, _ = ingest_file(args.target, args.solc)
    if args.fn:
        targets = [d for d in targets if args.fn in d.signature]
    if not targets:
        print(RED("no matching implemented function in target"), file=sys.stderr)
        return 1

    for doc in targets:
        rule(f"{doc.contract}.{doc.signature}")
        refs = index.search(doc.source, doc.signature, initial_k=args.initial_k,
                            final_k=args.top_k, exclude_ids=[doc.id], store=store)
        if not refs:
            print(DIM("  no references"))
            continue
        for i, r in enumerate(refs, 1):
            colour = GREEN if r.trust == "High" else YELLOW if r.trust == "Med" else DIM
            print(f"  {i}. {colour(r.trust):<6} freq={r.doc.guf:<3} "
                  f"d={r.s_sem:.3f} → {r.s_final:.3f}   "
                  f"{CYAN(r.doc.contract + '.' + r.doc.signature)}")
            print(DIM(f"     {r.doc.file}"))
        if args.show_prompt:
            print()
            print(render_references(refs))
    print()
    return 0


# ─────────────────────────────────────────────────────────────── optimise

def cmd_optimise(args) -> int:
    """The user-facing path: a bare contract in, a verified optimised contract out."""
    from solsmith.config import CONFIG
    from solsmith.optimise import optimise

    store = None
    if args.neo4j:
        from solsmith.kg.store import GraphStore
        store = GraphStore()

    print()
    rule(f"optimise {Path(args.target).name}")
    report = optimise(
        args.target, patcher_kind=args.patcher, alpha=args.alpha, beta=args.beta,
        solc=args.solc, index_path=args.index, priors_path=args.priors,
        store=store, keep_workdir=args.keep_workdir, verbose=True,
    )
    if store:
        store.close()

    print()
    rule("result")
    for r in report.rounds:
        mark = GREEN("accepted") if r.accepted else RED("rejected")
        gas = (f"  {r.runtime_delta:+d} runtime" if r.runtime_delta is not None else "")
        tier = f"  tier={r.tier}" if r.tier else ""
        adv = ("  exploit-closed" if r.adversarial_divergent else "")
        print(f"  {mark}  {CYAN(r.function)}  {','.join(r.patterns)}  "
              f"{DIM(r.mode)}{gas}{tier}{adv}")
        if not r.accepted:
            print(f"            {DIM(r.reason)}")
            if r.explanation:
                print(f"            {r.explanation}")

    print()
    print(f"  {BOLD(report.summary())}")
    if report.resolved:
        print(f"  {GREEN('resolved')}  {', '.join(sorted(set(report.resolved)))}")
    # "unpriced" rather than "$0.00" when the model is not in the price table: free and
    # unknown are different answers, and only one of them is a number.
    cost = report.usd_cost
    money = (" free" if cost == 0 and not report.tokens
             else f" ${cost:.4f}" if cost is not None
             else f" (cost unpriced for {CONFIG.llm.model})")
    print(f"  {DIM(f'{report.wall_clock_s:.1f}s, {report.tokens} tokens,{money}')}")

    if report.verification_broken:
        # Every round that reached the verifier came back with no tier at all. That is
        # not "the patches were not good enough", it is "the check never ran" -- and the
        # two are indistinguishable in the output above, which is how a harness that
        # would not compile passed for a clean no-op result.
        print(f"\n  {RED('verification never concluded')} -- every round that reached "
              f"the verifier returned tier=NONE.")
        # Built outside the f-string: a line break inside a replacement field is PEP 701
        # syntax, new in 3.12, and pyproject declares >= 3.10. On 3.10 or 3.11 this file
        # raises SyntaxError at import -- so `pip install` succeeds and then the CLI, the
        # entry point of the whole tool, fails with an error that names neither the
        # version nor the feature.
        _rerun = ('This is a harness or toolchain failure, not a result. Re-run '
                  'with --keep-workdir')
        print(f"  {DIM(_rerun)}")
        print(f"  {DIM('and compile test/solsmith/*.t.sol to see the error.')}\n")
        return 2

    if report.changed:
        out = Path(args.out) if args.out else Path(args.target).with_suffix(".optimised.sol")
        out.write_text(report.final_source)
        print(f"\n  wrote {BOLD(str(out))}\n")
    else:
        print(f"\n  {YELLOW('no verified improvement found; input left unchanged')}\n")
    # Whatever happened: a run that refused everything is the one worth reading.
    if args.report:
        import json
        Path(args.report).write_text(json.dumps({
            "contract": report.contract,
            "summary": report.summary(),
            "deploy_before": report.deploy_before, "deploy_after": report.deploy_after,
            "findings_before": report.findings_before,
            "findings_after": report.findings_after,
            "resolved": report.resolved,
            "total_runtime_delta": report.total_runtime_delta,
            "rounds": [r.__dict__ for r in report.rounds],
        }, indent=2))
        print(DIM(f"  wrote {args.report}"))
    return 0


# ─────────────────────────────────────────────────────────────── serve

def cmd_doctor(args) -> int:
    """Check the toolchain and data, and say what to do about anything missing."""
    from solsmith.doctor import FAIL, OK, WARN, checks

    print()
    rule("solsmith doctor")
    mark = {OK: GREEN("  ok  "), WARN: YELLOW(" warn "), FAIL: RED(" FAIL ")}
    results = checks()
    for c in results:
        print(f" {mark[c.status]} {BOLD(f'{c.name:<11}')} {c.detail}")
        if c.status != OK and c.fix:
            print(f"         {'':<11} {DIM('-> ' + c.fix)}")
    failed = sum(c.status == FAIL for c in results)
    warned = sum(c.status == WARN for c in results)
    print()
    if failed:
        print(f"  {RED(f'{failed} required check(s) failed')}: no contract can be optimised "
              f"until they pass.\n")
        return 1
    print(f"  {GREEN('ready')}" + (f" -- {warned} optional capability(ies) off, named above"
                                   if warned else "") + "\n")
    return 0


def cmd_serve(args) -> int:
    from solsmith.web.server import serve

    print()
    rule("solsmith serve")
    print(f"  {BOLD(f'http://127.0.0.1:{args.port}')}")
    print(f"  {DIM('bound to localhost only: this endpoint compiles and executes')}")
    print(f"  {DIM('contract code the caller supplies.')}\n")
    serve(port=args.port)
    return 0


# ─────────────────────────────────────────────────────────────── entry

def _sol_file(value: str) -> Path:
    """An existing Solidity source file, refused here rather than forty frames down.

    Every command that takes a target handed the path straight to Slither or to
    `read_text`. `optimise nope.sol` ended in a traceback closing on `FileNotFoundError`,
    a directory in `IsADirectoryError`, and a README in `SlitherError: ... is not the
    expected format '.sol'` -- three ways of saying "that is not a contract", none of
    them said. argparse turns the message below into its usage line and exit status 2.
    """
    path = Path(value)
    if not path.exists():
        raise argparse.ArgumentTypeError(f"no such file: {value}")
    if path.is_dir():
        raise argparse.ArgumentTypeError(
            f"{value} is a directory; give one .sol file "
            f"(a directory of them goes to `solsmith index --corpus`)")
    if path.suffix != ".sol":
        raise argparse.ArgumentTypeError(f"{value} is not a Solidity source file (.sol)")
    return path


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="solsmith",
        description="KG-guided joint gas optimisation and security repair for Solidity",
    )
    sub = ap.add_subparsers(dest="command", required=True)

    a = sub.add_parser("analyse", help="extract facts, retrieve patterns, plan a patch set")
    a.add_argument("target", type=_sol_file)
    a.add_argument("--solc", default=None, help="pin the compiler version")
    a.add_argument("--fn", default=None, help="only functions whose key contains this")
    a.add_argument("--alpha", type=float, default=0.5, help="weight on gas saving")
    a.add_argument("--beta", type=float, default=0.5, help="weight on security gain")
    a.add_argument("--top-k", type=int, default=8)
    a.add_argument("-v", "--verbose", action="store_true", help="show exclusions and why")
    a.add_argument("--json", default=None, help="also write a JSON report here")
    a.add_argument("--neo4j", action="store_true",
                   help="use the graph for evidence scoring (needs a running Neo4j)")
    a.add_argument("--priors", default=None, help="measured ESS priors JSON")
    a.add_argument("--manifest-flag", action="append",
                   help="project assertion, e.g. revert_strings_not_consumed")
    a.set_defaults(func=cmd_analyse)

    f = sub.add_parser("frontier", help="sweep alpha and show how the chosen plan shifts")
    f.add_argument("target", type=_sol_file)
    f.add_argument("--fn", default=None)
    f.add_argument("--solc", default=None)
    f.add_argument("--steps", type=int, default=6)
    f.add_argument("--top-k", type=int, default=8)
    f.add_argument("--priors", default=None, help="measured ESS priors JSON")
    f.set_defaults(func=cmd_frontier)

    p = sub.add_parser("patterns", help="dump the pattern library and validate it")
    p.set_defaults(func=cmd_patterns)

    i = sub.add_parser("index", help="build the code KG + vector index from a corpus")
    i.add_argument("--corpus", type=Path, required=True, help="directory of .sol files")
    i.add_argument("--out", type=Path, default=KG_INDEX)
    i.add_argument("--encoder", choices=["tfidf", "codebert"], default="tfidf")
    i.add_argument("--solc", default=None)
    i.add_argument("--limit", type=int, default=0, help="only the first N files")
    i.add_argument("--jobs", type=int, default=1,
                   help="parallel Slither workers; a real scrape needs this")
    i.add_argument("-v", "--verbose", action="store_true", help="list skipped files")
    i.add_argument("--neo4j", action="store_true",
                   help="also write the code layer (Contract/Function/StateVar/Modifier "
                        "and their edges) to Neo4j")
    i.add_argument("--reload", action="store_true",
                   help="with --neo4j: drop the existing code layer first, so stale "
                        "nodes from a previous corpus do not survive as orphans "
                        "(the curated pattern layer is left untouched)")
    i.set_defaults(func=cmd_index)

    r = sub.add_parser("retrieve", help="KG-RAG: retrieve repair exemplars for a function")
    r.add_argument("target", type=_sol_file)
    r.add_argument("--index", type=Path, default=KG_INDEX)
    r.add_argument("--fn", default=None, help="only functions whose signature contains this")
    r.add_argument("--solc", default=None)
    r.add_argument("--top-k", type=int, default=3, help="final references (paper: K=3)")
    r.add_argument("--initial-k", type=int, default=50, help="candidates before reranking")
    r.add_argument("--neo4j", action="store_true",
                   help="traverse the code layer to enrich each reference")
    r.add_argument("--show-prompt", action="store_true",
                   help="render the reference block as the patcher would receive it")
    r.set_defaults(func=cmd_retrieve)

    o = sub.add_parser("optimise", help="end to end: KG-guided patch with verified output")
    o.add_argument("target", type=_sol_file, help="a single .sol file; no project needed")
    o.add_argument("-o", "--out", default=None, help="where to write the result")
    o.add_argument("--patcher", choices=["llm", "deterministic"], default="llm")
    o.add_argument("--alpha", type=float, default=0.5, help="weight on gas saving")
    o.add_argument("--beta", type=float, default=0.5, help="weight on security gain")
    o.add_argument("--solc", default=None)
    o.add_argument("--index", type=Path, default=KG_INDEX,
                   help="code KG index for retrieval exemplars")
    o.add_argument("--priors", type=Path, default=ESS_PRIORS)
    o.add_argument("--neo4j", action="store_true")
    o.add_argument("--report", default=None, help="also write a JSON report here")
    o.add_argument("--keep-workdir", type=Path, default=None,
                   help="preserve the scaffolded project for inspection")
    o.set_defaults(func=cmd_optimise)

    d = sub.add_parser("doctor", help="check the toolchain and data, and how to fix gaps")
    d.set_defaults(func=cmd_doctor)

    sv = sub.add_parser("serve", help="browser interface for `optimise`")
    sv.add_argument("--port", type=int, default=8000)
    sv.set_defaults(func=cmd_serve)
    return ap


def app(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(app())
