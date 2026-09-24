"""KG-RAG retrieval over the code layer.

Implements SCPatcher (Li et al., 2026) sec 3.2 and Algorithm 1:

    1.  encode the target function, k-NN over the corpus by L2 distance      (Eq. 1)
    2.  stage 1  syntactic compatibility filter, with an empty-set fallback
    3.  stage 2  trust rescoring   S_final = S_sem / ln(f_freq + eps)        (Eq. 2)
    4.  stage 3  diversity-aware deduplication by clone group, take top-K

The one place this departs from the paper is `eps`, which Eq. 2 leaves unspecified.
It cannot be a smoothing epsilon in the usual sense: at eps = 1e-9 a function seen once
gets ln(1 + 1e-9) ~ 1e-9 in the denominator and its score explodes by nine orders of
magnitude, so a single unique-but-perfect match is ranked below every piece of
boilerplate in the corpus. `eps = 1.0` gives ln(2) = 0.69 at f = 1 and ln(3) = 1.10 at
f = 2 -- frequency still helps, monotonically, without annihilating rare candidates.
The value is exposed as a parameter because it is a judgement call, not a result.

Retrieval is *graph*-aware in the sense the paper intends: `guf` and `clone` are
properties carried on the `Function` nodes, computed corpus-wide in `kg/corpus.py`, and
the same nodes hang off `Contract` via `DECLARES`. The vector search is an index over
graph nodes, not a separate document store.
"""
from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from ..kg.corpus import ContractDoc, FunctionDoc
from ..kg.embed import DIM, Encoder, HashingTfidfEncoder, get_encoder

INITIAL_K = 50          # paper: Top-50 candidate sweep before reranking
FINAL_K = 3             # paper sec 4.5: K=3 is the sensitivity-analysis optimum
EPS = 1.0               # see module docstring


@dataclass
class Reference:
    """One retrieved exemplar, with the trust metadata the prompt template expects."""

    doc: FunctionDoc
    s_sem: float                 # L2 distance; lower is closer
    s_final: float               # after trust rescoring; lower is better
    trust: str                   # High | Med | Low

    # Graph neighbourhood, when a store was available to traverse for it: the state the
    # exemplar touches, the modifiers guarding it, the helpers it calls.
    context: dict = field(default_factory=dict)

    def to_prompt_block(self, index: int, max_chars: int = 1200) -> str:
        """Render in the shape of SCPatcher Figure 2's KG Semantic Reference.

        Figure 2 shows the function body alone. A body alone is frequently not enough to
        imitate safely -- whether a withdrawal is guarded, and by what, is a fact about
        its *neighbourhood* -- so when the graph could be traversed the declarations and
        guards come with it.
        """
        src = self.doc.source
        if len(src) > max_chars:
            src = src[:max_chars] + "\n// ... truncated"
        block = (f"Ref {index}: [Trust: {self.trust} | Freq: {self.doc.guf}] "
                 f"{self.doc.contract}.{self.doc.signature}\n"
                 f"```solidity\n{src}\n```")

        state = self.context.get("state") or []
        mods = self.context.get("modifiers") or []
        callees = self.context.get("callees") or []
        if state:
            decls = "; ".join(f"{v['type']} {v.get('visibility', '')} {v['name']}".strip()
                              for v in state[:6])
            block += f"\n   touches state: {decls}"
        if mods:
            block += f"\n   guarded by: {', '.join(mods)}"
        if callees:
            block += f"\n   calls: {', '.join(c['signature'] for c in callees[:4])}"
        return block


def signature_compatible(query_types: Sequence[str], cand_types: Sequence[str]) -> bool:
    """Algorithm 1 stage 1: Sig_req subset-of candidate signature.

    Multiset containment on parameter types. A query taking (address, uint256) is
    served by a candidate taking (address, uint256, bytes) but not by one taking
    (address) -- the exemplar must at least show how the required arguments are handled.
    """
    need, have = Counter(query_types), Counter(cand_types)
    return all(have[t] >= n for t, n in need.items())


def trust_label(guf: int, thresholds: tuple[int, int]) -> str:
    hi, mid = thresholds
    if guf >= hi:
        return "High"
    if guf >= mid:
        return "Med"
    return "Low"


class CodeIndex:
    """Vector index over the `Function` nodes of the code layer."""

    def __init__(self, docs: list[FunctionDoc], vectors: np.ndarray, encoder: Encoder,
                 guf_thresholds: tuple[int, int] | None = None,
                 contracts: list[ContractDoc] | None = None):
        if len(docs) != len(vectors):
            raise ValueError(f"{len(docs)} docs vs {len(vectors)} vectors")
        self.docs = docs
        self.vectors = vectors.astype(np.float32)
        self.encoder = encoder
        self.guf_thresholds = guf_thresholds or self._derive_thresholds(docs)
        # Carried only so the graph can be rebuilt from the index. Retrieval never reads
        # them: a `ContractDoc` holds the declared state, which is what `StateVar` nodes
        # and `OWNS` edges are made of, and re-deriving that means re-running Slither
        # over the whole corpus -- hours, to reproduce something already computed.
        self.contracts = contracts or []

    # ------------------------------------------------------------------ construction
    @staticmethod
    def _derive_thresholds(docs: list[FunctionDoc]) -> tuple[int, int]:
        """High/Med/Low cut points from the corpus's own GUF distribution.

        Absolute thresholds would be meaningless: 'seen 5 times' is unremarkable in a
        5,000-contract scrape and extraordinary in a 200-file library.
        """
        gufs = sorted(d.guf for d in docs) or [1]
        hi = int(np.percentile(gufs, 90))
        mid = int(np.percentile(gufs, 60))
        return (max(hi, 2), max(mid, 2))

    @classmethod
    def build(cls, docs: list[FunctionDoc], encoder: Encoder | str = "tfidf",
              contracts: list[ContractDoc] | None = None) -> CodeIndex:
        enc = get_encoder(encoder) if isinstance(encoder, str) else encoder
        sources = [d.source for d in docs]
        if isinstance(enc, HashingTfidfEncoder):
            enc.fit(sources)          # idf is corpus-relative, so fit before encoding
        vectors = enc.encode(sources) if sources else np.zeros((0, DIM), np.float32)
        return cls(docs, vectors, enc, contracts=contracts)

    # ------------------------------------------------------------------ persistence
    def save(self, path: Path | str) -> Path:
        path = Path(path)
        path.mkdir(parents=True, exist_ok=True)
        np.save(path / "vectors.npy", self.vectors)
        with (path / "docs.jsonl").open("w") as fh:
            for d in self.docs:
                fh.write(json.dumps(d.__dict__) + "\n")
        with (path / "contracts.jsonl").open("w") as fh:
            for c in self.contracts:
                fh.write(json.dumps(c.__dict__) + "\n")
        meta = {"encoder": self.encoder.name, "dim": int(self.vectors.shape[1])
                if len(self.vectors) else DIM,
                "guf_thresholds": list(self.guf_thresholds), "n_docs": len(self.docs)}
        idf = getattr(self.encoder, "_idf", None)
        if idf is not None:
            np.save(path / "idf.npy", idf)
        (path / "meta.json").write_text(json.dumps(meta, indent=2))
        return path

    @classmethod
    def load(cls, path: Path | str) -> CodeIndex:
        path = Path(path)
        meta = json.loads((path / "meta.json").read_text())
        vectors = np.load(path / "vectors.npy")
        docs = [FunctionDoc(**json.loads(line))
                for line in (path / "docs.jsonl").read_text().splitlines() if line]
        # Absent in indexes built before contracts were persisted; those still load and
        # retrieve, they just cannot rebuild the graph without a re-ingest.
        cpath = path / "contracts.jsonl"
        contracts = [ContractDoc(**json.loads(line))
                     for line in cpath.read_text().splitlines() if line] \
            if cpath.exists() else []
        enc = get_encoder(meta["encoder"])
        idf_path = path / "idf.npy"
        if idf_path.exists() and isinstance(enc, HashingTfidfEncoder):
            enc._idf = np.load(idf_path)
        return cls(docs, vectors, enc,
                   tuple(meta["guf_thresholds"]),
                   contracts=contracts)

    # ------------------------------------------------------------------ retrieval
    def search(self, query_source: str, query_signature: str = "",
               initial_k: int = INITIAL_K, final_k: int = FINAL_K, eps: float = EPS,
               exclude_ids: Sequence[str] = (), store=None) -> list[Reference]:
        """Full four-step pipeline. Returns at most `final_k` references.

        `store` is optional and only affects the *final* K: traversing the neighbourhood
        of fifty candidates to discard forty-seven of them would be wasted queries.
        """
        if not self.docs:
            return []

        # ---- Eq. 1: semantic k-NN ------------------------------------------------
        v_q = self.encoder.encode([query_source])[0]
        dists = np.linalg.norm(self.vectors - v_q, axis=1)

        excluded = set(exclude_ids)
        order = np.argsort(dists)
        initial: list[tuple[int, float]] = []
        for idx in order:
            doc = self.docs[idx]
            if doc.id in excluded:
                continue          # never retrieve the query function as its own exemplar
            initial.append((int(idx), float(dists[idx])))
            if len(initial) >= initial_k:
                break

        # ---- Algorithm 1 stage 1: syntactic compatibility ------------------------
        q_types: tuple[str, ...] = ()
        if "(" in query_signature:
            inner = query_signature[query_signature.find("(") + 1:
                                    query_signature.rfind(")")]
            q_types = tuple(p.strip() for p in inner.split(",") if p.strip())

        filtered = [(i, d) for i, d in initial
                    if signature_compatible(q_types, self.docs[i].param_types)]
        if not filtered:
            filtered = initial          # paper's explicit fallback: never return empty

        # ---- Algorithm 1 stage 2: trust rescoring (Eq. 2) ------------------------
        scored = [(i, s_sem, s_sem / math.log(self.docs[i].guf + eps))
                  for i, s_sem in filtered]
        scored.sort(key=lambda t: t[2])

        # ---- Algorithm 1 stage 3: diversity-aware deduplication ------------------
        out: list[Reference] = []
        seen_clones: set[str] = set()
        for i, s_sem, s_final in scored:
            doc = self.docs[i]
            if doc.clone and doc.clone in seen_clones:
                continue
            seen_clones.add(doc.clone)
            out.append(Reference(doc=doc, s_sem=s_sem, s_final=s_final,
                                 trust=trust_label(doc.guf, self.guf_thresholds)))
            if len(out) >= final_k:
                break

        if store is not None:
            for ref in out:
                try:
                    ref.context = store.function_context(ref.doc.id)
                except Exception:                              # noqa: BLE001
                    # Enrichment is a bonus; a database hiccup must not cost the caller
                    # its references.
                    ref.context = {}
        return out


def render_references(refs: list[Reference]) -> str:
    """The `Ref_text` block of SCPatcher Figure 2, ready to paste into a prompt."""
    if not refs:
        return "(no references retrieved)"
    return "\n\n".join(r.to_prompt_block(i) for i, r in enumerate(refs, 1))
