#!/usr/bin/env python3
"""How many distinct blacklist contexts does each key scheme actually produce?

`failure_context` keys a FAILED_IN edge on the alphabetically first active precondition,
independent of the pattern. The claim in BUILD_ORDER sec 7 point 4 is that this collapses
to one bucket on this corpus, making a "contextual" blacklist behave globally. That is
checkable without running anything: extract the facts, and compare the key each scheme
would produce for every (pattern, function) a round could be planned on.
"""
import collections
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.kg.corpus import solc_for_pragma
from solsmith.kg.facts import extract_facts
from solsmith.kg.patterns import load_patterns, load_preconditions
from solsmith.retrieval.retriever import ConstrainedRetriever

CORPUS = Path(sys.argv[1] if len(sys.argv) > 1
              else "corpus/smartbugs/reentrancy")
patterns, preconds = load_patterns(), load_preconditions()
by_id = {p.id: p for p in patterns}
retr = ConstrainedRetriever(None, patterns, preconds)

current = collections.defaultdict(collections.Counter)   # pattern -> Counter(key)
scoped = collections.defaultdict(collections.Counter)
n_fn = 0
for f in sorted(CORPUS.glob("*.sol")):
    try:
        binpath = solc_for_pragma(f.read_text())
        ex = extract_facts(str(f), str(binpath) if binpath else None)
        facts_by_fn = ex.for_contract(ex.contracts[0] if getattr(ex,'contracts',None) else None)
    except Exception as exc:              # noqa: BLE001
        # Reported, never swallowed: a corpus file that will not compile is a datum, and
        # a silent `continue` here is how the first version of this script printed
        # "0 functions" without saying why.
        print(f"  SKIP {f.name[:30]}: {type(exc).__name__}: {str(exc)[:90]}")
        continue
    for facts in facts_by_fn.values():
        res = retr.retrieve(facts, top_k=16)
        active = set(res.active_preconditions)
        if not active:
            continue
        n_fn += 1
        for sp in res.candidates:
            pid = sp.pattern.id
            current[pid][tuple(sorted(active)[:1])] += 1
            req = sorted(set(by_id[pid].requires or []) & active)
            scoped[pid][tuple(req) if req else tuple(sorted(active)[:1])] += 1

print(f"{n_fn} functions with an active context\n")
print(f"{'pattern':34} {'keys now':>9} {'keys scoped':>12}   dominant key now")
for pid in sorted(set(current) | set(scoped)):
    c, s = current[pid], scoped[pid]
    if not c:
        continue
    top, n = c.most_common(1)[0]
    share = n / sum(c.values())
    print(f"{pid:34} {len(c):>9} {len(s):>12}   {top[0] if top else '-':26} {share:.0%}")
allc = collections.Counter(k for c in current.values() for k, n in c.items() for _ in range(n))
alls = collections.Counter(k for c in scoped.values() for k, n in c.items() for _ in range(n))
print()
print("per-pattern key sets (the bucketing that actually decides a FAILED_IN edge):")
for pid in sorted(set(current) | set(scoped)):
    if not current[pid]:
        continue
    now = sorted(k[0] for k in current[pid])
    sc = sorted("+".join(k) for k in scoped[pid])
    edges = sum(len(k) for k, n in scoped[pid].items() for _ in range(n)) / max(sum(scoped[pid].values()), 1)
    print(f"  {pid}")
    print(f"      now   : {now}")
    print(f"      scoped: {sc}   (edges written per failure: {edges:.2f})")
print(f"\ndistinct keys across all patterns: now {len(allc)}, scoped {len(alls)}")
print("top keys now   :", [(k[0], n) for k, n in allc.most_common(4)])
print("top keys scoped:", [("+".join(k) or "-", n) for k, n in alls.most_common(4)])
