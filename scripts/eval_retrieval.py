#!/usr/bin/env python3
"""Intrinsic evaluation of the code-layer retriever.

    python scripts/eval_retrieval.py .kgindex .kgindex-codebert

SCPatcher reports only end-to-end repair rates, so the retrieval stage is never measured
on its own -- if the k-NN were near-random, the ablation in their Table 2 would still
show RAG helping, because the LLM does the work. This script isolates it.

**Ground truth for free.** Clone groups are computed independently of any embedding: two
functions are in the same group iff their normalised token streams are identical. So for
any query drawn from a group of size >= 2, the other members are known relevant
documents, and a retriever that cannot rank a *token-identical* function highly is not
doing anything a downstream LLM should be trusted to rely on.

This is a lower bound on difficulty, not an upper bound on quality: real repair retrieval
needs to find functions that are semantically related but lexically different, which is
strictly harder than what is measured here.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.retrieval.rag import CodeIndex


def evaluate(index: CodeIndex, max_queries: int = 500, seed: int = 7) -> dict:
    groups: dict[str, list[int]] = {}
    for i, doc in enumerate(index.docs):
        groups.setdefault(doc.clone, []).append(i)

    queryable = [i for cid, members in groups.items() if len(members) >= 2
                 for i in members]
    if not queryable:
        return {"n_queries": 0}

    rng = np.random.default_rng(seed)
    if len(queryable) > max_queries:
        queryable = list(rng.choice(queryable, size=max_queries, replace=False))

    vectors = index.vectors
    hits1 = hits10 = 0
    rr_total = 0.0
    random_r1 = 0.0

    for qi in queryable:
        relevant = {j for j in groups[index.docs[qi].clone] if j != qi}
        dists = np.linalg.norm(vectors - vectors[qi], axis=1)
        dists[qi] = np.inf                      # never retrieve the query itself
        order = np.argsort(dists)

        rank = next((r for r, j in enumerate(order, 1) if j in relevant), None)
        if rank is not None:
            rr_total += 1.0 / rank
            hits1 += rank == 1
            hits10 += rank <= 10
        # chance of a relevant doc landing at rank 1 by luck
        random_r1 += len(relevant) / (len(index.docs) - 1)

    n = len(queryable)
    return {
        "n_queries": n,
        "n_docs": len(index.docs),
        "recall@1": hits1 / n,
        "recall@10": hits10 / n,
        "mrr": rr_total / n,
        "random_recall@1": random_r1 / n,
    }


def evaluate_labelled(index: CodeIndex, max_queries: int = 400, k: int = 3,
                      seed: int = 7) -> dict:
    """Retrieval scored against vulnerability-class labels.

    The clone-group evaluation above has a structural weakness: clone groups are defined
    by the same token normalisation the TF-IDF encoder consumes, so a lexical model
    scores near 1.0 almost by construction. It checks the plumbing, not the ranking.

    A labelled corpus fixes that. SmartBugs annotates each contract with the
    vulnerability it exhibits, so for a query drawn from a reentrancy contract the
    relevant exemplars are the *other* reentrancy functions -- a relation no encoder here
    has any lexical shortcut to, since two reentrant withdrawals can share almost no
    tokens. This is the retrieval question the repair task actually asks, and SCPatcher
    reports no equivalent: their evaluation is end-to-end repair rate, which cannot
    separate a good retriever from a capable LLM downstream.

    Precision@k is reported against the base rate of the query's own class, because with
    ten unevenly-sized classes an unweighted number is unreadable: guessing the majority
    class alone would score 0.48 on this corpus.
    """
    labelled = [i for i, d in enumerate(index.docs) if d.label]
    if not labelled:
        return {"n_queries": 0}

    by_label: dict[str, list[int]] = {}
    for i in labelled:
        by_label.setdefault(index.docs[i].label, []).append(i)

    rng = np.random.default_rng(seed)
    queries = list(rng.choice(labelled, size=min(max_queries, len(labelled)),
                              replace=False))

    hits = 0.0
    base = 0.0
    lift_by_class: dict[str, list[float]] = {}
    for qi in queries:
        label = index.docs[qi].label
        dists = np.linalg.norm(index.vectors[labelled] - index.vectors[qi], axis=1)
        order = np.argsort(dists)
        top = [labelled[j] for j in order if labelled[j] != qi][:k]
        if not top:
            continue
        precision = sum(index.docs[j].label == label for j in top) / len(top)
        # chance of drawing the query's class at random from the labelled pool
        chance = (len(by_label[label]) - 1) / (len(labelled) - 1)
        hits += precision
        base += chance
        lift_by_class.setdefault(label, []).append(precision - chance)

    n = len(queries)
    return {
        "n_queries": n,
        f"precision@{k}": hits / n,
        "chance": base / n,
        "lift": (hits - base) / n,
        "per_class": {c: float(np.mean(v)) for c, v in sorted(lift_by_class.items())},
    }


def distance_spread(index: CodeIndex, sample: int = 400, seed: int = 7) -> dict:
    """How much the metric actually separates documents.

    An encoder whose pairwise distances all sit in a narrow band cannot rank: the top-50
    sweep becomes a near-arbitrary slice, and every downstream stage inherits that.
    """
    rng = np.random.default_rng(seed)
    n = len(index.vectors)
    idx = rng.choice(n, size=min(sample, n), replace=False)
    sub = index.vectors[idx]
    d = np.linalg.norm(sub[:, None, :] - sub[None, :, :], axis=-1)
    off = d[~np.eye(len(sub), dtype=bool)]
    return {"mean": float(off.mean()), "std": float(off.std()),
            "p05": float(np.percentile(off, 5)), "p95": float(np.percentile(off, 95)),
            "spread_ratio": float(off.std() / max(off.mean(), 1e-9))}


def main() -> int:
    paths = sys.argv[1:] or [".kgindex"]
    print(f"{'index':<24} {'encoder':<10} {'R@1':>7} {'R@10':>7} {'MRR':>7} "
          f"{'chance':>8} {'d_mean':>8} {'d_std':>8} {'spread':>7}")
    print("-" * 96)
    for p in paths:
        index = CodeIndex.load(p)
        m = evaluate(index)
        s = distance_spread(index)
        if not m["n_queries"]:
            print(f"{p:<24} no clone groups with >= 2 members")
            continue
        print(f"{p:<24} {index.encoder.name:<10} {m['recall@1']:>7.3f} "
              f"{m['recall@10']:>7.3f} {m['mrr']:>7.3f} {m['random_recall@1']:>8.5f} "
              f"{s['mean']:>8.3f} {s['std']:>8.3f} {s['spread_ratio']:>7.3f}")
    print(f"\n{m['n_queries']} queries over {m['n_docs']} functions")

    print(f"\n{'index':<24} {'encoder':<10} {'P@3':>7} {'chance':>8} {'lift':>8}")
    print("-" * 62)
    lifts: dict[str, dict] = {}
    for p in paths:
        index = CodeIndex.load(p)
        lab = evaluate_labelled(index)
        if not lab["n_queries"]:
            print(f"{p:<24} {index.encoder.name:<10}  (no labelled documents)")
            continue
        lifts[p] = lab
        print(f"{p:<24} {index.encoder.name:<10} {lab['precision@3']:>7.3f} "
              f"{lab['chance']:>8.3f} {lab['lift']:>+8.3f}")
    for p, lab in lifts.items():
        print(f"\nper-class lift over chance [{p}]")
        for cls, v in sorted(lab["per_class"].items(), key=lambda t: -t[1]):
            print(f"  {cls:<28} {v:+.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
