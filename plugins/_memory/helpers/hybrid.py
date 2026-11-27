"""Keyword retrieval (BM25) and reciprocal rank fusion, for hybrid memory
search. Dependency-free - BM25 is a few lines and avoids pulling in rank_bm25.

Why: the memory store is pure semantic (FAISS cosine). Vector search is weak
for the exact tokens coding work leans on - function names, filenames like
`_50_infection_check.py`, error strings, config keys - where a term either
matches or it does not. BM25 covers that; reciprocal rank fusion (RRF) blends
the two rankings without needing their scores to be comparable.
"""

from __future__ import annotations

import math
import re
from collections import Counter

# Split on anything but letters/digits, so an identifier like
# `_50_infection_check.py` becomes {50, infection, check, py} - its rare parts
# are what make an exact query rank it highly.
_TOKEN = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> list[str]:
    return _TOKEN.findall((text or "").lower())


class BM25:
    """Okapi BM25 over a fixed corpus of pre-tokenised documents."""

    def __init__(self, corpus: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.corpus = corpus
        self.k1, self.b = k1, b
        self.n = len(corpus)
        self.avgdl = (sum(len(d) for d in corpus) / self.n) if self.n else 0.0
        self.tf = [Counter(doc) for doc in corpus]
        df: Counter = Counter()
        for doc in corpus:
            df.update(set(doc))
        # +1 inside the log keeps idf non-negative even for very common terms.
        self.idf = {t: math.log(1 + (self.n - freq + 0.5) / (freq + 0.5)) for t, freq in df.items()}

    def scores(self, query: list[str]) -> list[float]:
        if not self.n or self.avgdl == 0:
            return [0.0] * self.n
        out = [0.0] * self.n
        q = [t for t in query if t in self.idf]
        for i, tf in enumerate(self.tf):
            dl = len(self.corpus[i])
            denom_norm = self.k1 * (1 - self.b + self.b * dl / self.avgdl)
            s = 0.0
            for t in q:
                f = tf.get(t, 0)
                if f:
                    s += self.idf[t] * (f * (self.k1 + 1)) / (f + denom_norm)
            out[i] = s
        return out

    def top(self, query: list[str], limit: int) -> list[int]:
        """Indices of the best-scoring documents (score > 0), best first."""
        scored = [(s, i) for i, s in enumerate(self.scores(query)) if s > 0]
        scored.sort(key=lambda si: si[0], reverse=True)
        return [i for _, i in scored[:limit]]


def reciprocal_rank_fusion(ranked_lists: list[list], k: int = 60) -> dict:
    """RRF: an item's score is sum(1 / (k + rank)) over the lists it appears
    in (rank 0-based). k damps the weight of deep ranks (60 is the common
    default). Returns {item: score}."""
    scores: dict = {}
    for ranked in ranked_lists:
        for rank, item in enumerate(ranked):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank + 1)
    return scores


def fuse(*ranked_lists: list, k: int = 60) -> list:
    """Items from several rankings, fused by RRF, best first (deterministic:
    ties break by first appearance across the lists)."""
    order = {}
    for ranked in ranked_lists:
        for item in ranked:
            order.setdefault(item, len(order))
    scores = reciprocal_rank_fusion(list(ranked_lists), k=k)
    return sorted(scores, key=lambda item: (-scores[item], order[item]))
