"""Function encoders for the vector half of KG-RAG.

SCPatcher embeds graph nodes with CodeBERT and does k-NN over the result. CodeBERT is
768-dimensional, which is why `schema.py` declares the Neo4j vector index at 768 -- both
encoders here emit that width so the index does not have to change when you switch.

Two implementations, because they trade off differently:

  `codebert`  microsoft/codebert-base, mean-pooled. What the paper uses. Needs torch and
              transformers -- roughly 2.5 GB of wheels plus a 500 MB checkpoint.

  `tfidf`     Hashed TF-IDF over the normalised token n-grams from `corpus.tokenize`.
              No heavyweight dependency, deterministic, and fast enough to re-index the
              whole corpus between edits.

`tfidf` is the default so the pipeline runs on a clean checkout. It is a lexical model:
it matches code that *looks* alike, which for Type-2 clones is most of what the trust
signal rewards anyway, but it will not connect two implementations of the same idea
written differently. That is precisely what CodeBERT buys, and it is the reason the
comparison is worth running as an ablation rather than asserting one is better.
"""
from __future__ import annotations

import hashlib
import math
from collections import Counter
from collections.abc import Sequence
from typing import Protocol

import numpy as np

from .corpus import tokenize

DIM = 768


class Encoder(Protocol):
    name: str
    dim: int

    def encode(self, texts: Sequence[str]) -> np.ndarray: ...


def _l2(mat: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    return mat / np.maximum(norms, 1e-12)


# --------------------------------------------------------------------------------------
# Hashed TF-IDF
# --------------------------------------------------------------------------------------

def _ngrams(tokens: list[str], n_max: int = 3) -> list[str]:
    grams: list[str] = list(tokens)
    for n in range(2, n_max + 1):
        grams.extend(" ".join(tokens[i:i + n]) for i in range(len(tokens) - n + 1))
    return grams


def _bucket(gram: str, dim: int) -> tuple[int, float]:
    """Signed hashing trick: bucket index plus a +/-1 sign.

    The sign makes collisions cancel in expectation instead of always accumulating,
    which matters at 768 dimensions over a vocabulary this size.
    """
    h = hashlib.blake2b(gram.encode(), digest_size=8).digest()
    v = int.from_bytes(h, "big")
    return v % dim, (1.0 if (v >> 63) & 1 else -1.0)


class HashingTfidfEncoder:
    """Deterministic lexical encoder over normalised Solidity tokens."""

    name = "tfidf"

    def __init__(self, dim: int = DIM, n_max: int = 3):
        self.dim = dim
        self.n_max = n_max
        self._idf: np.ndarray | None = None

    def fit(self, texts: Sequence[str]) -> HashingTfidfEncoder:
        """Compute per-bucket inverse document frequency over the corpus.

        Without this the encoder is plain TF and every function is dominated by the
        boilerplate every function shares (`function ID ( ) ID { ... }`).
        """
        df = np.zeros(self.dim, dtype=np.float64)
        n_docs = 0
        for text in texts:
            n_docs += 1
            seen = {_bucket(g, self.dim)[0] for g in _ngrams(tokenize(text), self.n_max)}
            for idx in seen:
                df[idx] += 1.0
        self._idf = np.log((1.0 + n_docs) / (1.0 + df)) + 1.0
        return self

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            counts = Counter(_ngrams(tokenize(text), self.n_max))
            for gram, tf in counts.items():
                idx, sign = _bucket(gram, self.dim)
                # Sublinear tf: a construct repeated ten times is not ten times as
                # characteristic of the function as one used once.
                out[row, idx] += sign * (1.0 + math.log(tf))
            if self._idf is not None:
                out[row] *= self._idf
        return _l2(out)


# --------------------------------------------------------------------------------------
# CodeBERT
# --------------------------------------------------------------------------------------

class CodeBertEncoder:
    """microsoft/codebert-base with attention-masked mean pooling.

    Mean pooling rather than the `[CLS]` vector: CodeBERT's CLS is not trained with a
    sentence-level objective, so pooled token states are the better sentence embedding
    and are what the sentence-embedding literature settled on for BERT-family encoders.
    """

    name = "codebert"

    def __init__(self, model_id: str = "microsoft/codebert-base", batch_size: int = 16,
                 max_length: int = 512, device: str | None = None):
        import torch
        from transformers import AutoModel, AutoTokenizer

        self._torch = torch
        self.dim = DIM
        self.batch_size = batch_size
        self.max_length = max_length
        self.device = device or ("cuda" if torch.cuda.is_available()
                                 else "mps" if torch.backends.mps.is_available()
                                 else "cpu")
        self.tokenizer = AutoTokenizer.from_pretrained(model_id)
        self.model = AutoModel.from_pretrained(model_id).to(self.device).eval()

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        torch = self._torch
        chunks: list[np.ndarray] = []
        with torch.no_grad():
            for i in range(0, len(texts), self.batch_size):
                batch = list(texts[i:i + self.batch_size])
                enc = self.tokenizer(batch, padding=True, truncation=True,
                                     max_length=self.max_length, return_tensors="pt")
                enc = {k: v.to(self.device) for k, v in enc.items()}
                hidden = self.model(**enc).last_hidden_state
                mask = enc["attention_mask"].unsqueeze(-1).float()
                pooled = (hidden * mask).sum(1) / mask.sum(1).clamp(min=1e-9)
                chunks.append(pooled.cpu().numpy().astype(np.float32))
        return _l2(np.vstack(chunks)) if chunks else np.zeros((0, self.dim), np.float32)


def get_encoder(name: str = "tfidf", **kwargs) -> Encoder:
    if name == "tfidf":
        return HashingTfidfEncoder(**kwargs)
    if name == "codebert":
        return CodeBertEncoder(**kwargs)
    raise ValueError(f"unknown encoder {name!r}; expected 'tfidf' or 'codebert'")
