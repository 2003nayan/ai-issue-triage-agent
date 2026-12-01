"""Cover pgvector search and loading a prepared index."""

import numpy as np

from app.services.search import IssueSearch
from scripts.load_index import load
from scripts.semantic_search import MODEL


class FakeEmbedder:
    def query(self, text):
        return np.array([1.0] + [0.0] * 383, dtype=np.float32)


def test_load_index_and_rank_by_cosine(pool, tmp_path):
    vectors = np.zeros((3, 384), dtype=np.float32)
    vectors[0, 1] = 1.0
    vectors[1, 0] = 1.0
    vectors[2, :2] = [0.6, 0.8]
    index = tmp_path / "index.npz"
    np.savez(index, numbers=[1, 2, 3], titles=["a", "b", "c"], reports=["ra", "rb", "rc"], documents=vectors, model=MODEL)
    assert load(pool, index, "owner/repo") == 3
    assert load(pool, index, "owner/repo") == 3
    results = IssueSearch(pool, FakeEmbedder(), "owner/repo").search("query", limit=2)
    assert [item["number"] for item in results] == [2, 3]
    assert IssueSearch(pool, FakeEmbedder(), "other/repo").search("query") == []
