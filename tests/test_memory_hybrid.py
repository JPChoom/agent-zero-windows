"""Hybrid-memory primitives (plugins/_memory/helpers/hybrid.py): BM25 keyword
retrieval and reciprocal rank fusion - T2."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugins._memory.helpers import hybrid


def test_tokenize_splits_identifiers_into_searchable_parts():
    assert hybrid.tokenize("_50_infection_check.py") == ["50", "infection", "check", "py"]
    assert hybrid.tokenize("How did I FIX a GPU-memory issue?") == ["how", "did", "i", "fix", "a", "gpu", "memory", "issue"]
    assert hybrid.tokenize("") == []


def test_bm25_ranks_the_document_with_the_rare_query_terms_first():
    docs = [
        "the server failed to start because the port was busy",
        "fixed the infection check by splitting the message in _50_infection_check.py",
        "general notes about gpu memory and context size tuning",
    ]
    bm = hybrid.BM25([hybrid.tokenize(d) for d in docs])
    top = bm.top(hybrid.tokenize("_50_infection_check.py"), limit=3)
    assert top and top[0] == 1  # the doc that actually names the file


def test_bm25_returns_nothing_for_unknown_terms_and_handles_empty_corpus():
    bm = hybrid.BM25([hybrid.tokenize("alpha beta"), hybrid.tokenize("gamma delta")])
    assert bm.top(hybrid.tokenize("zeta"), limit=5) == []
    empty = hybrid.BM25([])
    assert empty.scores(["x"]) == [] and empty.top(["x"], 3) == []


def test_rrf_rewards_items_ranked_well_in_both_lists():
    # 'b' is 2nd then 1st; 'a' is 1st then 4th. Appearing high in both should win.
    scores = hybrid.reciprocal_rank_fusion([["a", "b", "c"], ["b", "x", "y", "a"]], k=60)
    assert scores["b"] > scores["a"] > scores["c"]
    assert scores["x"] > 0


def test_fuse_is_deterministic_and_merges_both_rankings():
    vector = ["doc3", "doc1", "doc9"]      # semantic hits
    keyword = ["doc1", "doc7", "doc3"]     # bm25 hits
    fused = hybrid.fuse(vector, keyword, k=60)
    assert fused[0] in ("doc1", "doc3")    # the two that both lists rank high
    assert set(fused) == {"doc1", "doc3", "doc9", "doc7"}
    assert hybrid.fuse(vector, keyword) == hybrid.fuse(vector, keyword)  # stable


def test_a_keyword_only_hit_still_surfaces_through_fusion():
    # A doc the vector list missed entirely but keyword found is included.
    fused = hybrid.fuse(["v1", "v2"], ["k1", "v1"], k=60)
    assert "k1" in fused


# -- Memory.search_hybrid glue (fake db) ---------------------------------------

import asyncio
from dataclasses import dataclass


@dataclass
class _Doc:
    page_content: str
    metadata: dict


class _FakeDB:
    def __init__(self, docs):
        self._docs = {d.metadata["id"]: d for d in docs}
        self.vector_hits = []  # [(id, score)] the vector search "returns"

    def get_all_docs(self):
        return self._docs

    def get_by_ids(self, ids):
        ids = ids if isinstance(ids, list) else [ids]
        return [self._docs[i] for i in ids if i in self._docs]

    async def asimilarity_search_with_relevance_scores(self, query, k, score_threshold, filter):
        res = [(self._docs[i], s) for i, s in self.vector_hits if i in self._docs]
        if filter:
            res = [(d, s) for d, s in res if filter(d.metadata)]
        return res[:k]


def _memory(docs):
    from plugins._memory.helpers.memory import Memory
    return Memory(db=_FakeDB(docs), memory_subdir="test")


def test_search_hybrid_surfaces_a_keyword_only_match():
    docs = [
        _Doc("the server port was busy on startup", {"id": "d1", "area": "main"}),
        _Doc("fixed the infection check by splitting the message in _50_infection_check.py", {"id": "d2", "area": "main"}),
        _Doc("general notes about gpu memory tuning", {"id": "d3", "area": "main"}),
    ]
    mem = _memory(docs)
    mem.db.vector_hits = [("d1", 0.9), ("d3", 0.8)]  # vector search misses d2
    out = asyncio.run(mem.search_hybrid("_50_infection_check.py", limit=3, threshold=0.75))
    assert "d2" in [d.metadata["id"] for d in out]  # BM25 surfaced the filename match


def test_search_hybrid_falls_back_to_vector_when_no_keyword_hit():
    mem = _memory([_Doc("alpha text", {"id": "a", "area": "main"}), _Doc("beta text", {"id": "b", "area": "main"})])
    mem.db.vector_hits = [("b", 0.9), ("a", 0.8)]
    out = asyncio.run(mem.search_hybrid("zeta unknownword", limit=2, threshold=0.5))
    assert [d.metadata["id"] for d in out] == ["b", "a"]  # vector order preserved


def test_search_hybrid_respects_the_area_filter():
    docs = [
        _Doc("infection check fix _50_infection_check.py", {"id": "m", "area": "main"}),
        _Doc("infection check solution _50_infection_check.py", {"id": "s", "area": "solutions"}),
    ]
    mem = _memory(docs)
    mem.db.vector_hits = []  # nothing clears the vector threshold
    out = asyncio.run(mem.search_hybrid("_50_infection_check.py", limit=5, threshold=0.99, filter="area == 'main'"))
    assert [d.metadata["id"] for d in out] == ["m"]  # 'solutions' excluded though BM25 matched it
