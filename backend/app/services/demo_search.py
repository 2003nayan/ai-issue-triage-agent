"""Load a prepared issue index and rank matches for pasted reports."""

from threading import Lock

import numpy as np
from fastembed import TextEmbedding

from scripts.semantic_search import MODEL, unit_vectors


class DemoSearch:
    def __init__(self, index, cache_dir=None):
        with np.load(index, allow_pickle=False) as data:
            if data["model"].item() != MODEL:
                raise ValueError("The search index was built with a different model.")
            self.numbers = data["numbers"]
            self.titles = data["titles"].tolist()
            self.reports = data["reports"].tolist()
            self.documents = data["documents"]
        self.model = TextEmbedding(MODEL, cache_dir=cache_dir, threads=4)
        self.lock = Lock()

    def search(self, report, limit=5):
        with self.lock:
            query = unit_vectors(self.model.query_embed([report]))[0]
        scores = self.documents @ query
        indices = np.argsort(-scores, kind="stable")[:limit]
        return [
            {
                "number": int(self.numbers[index]),
                "title": self.titles[index],
                "report": self.reports[index],
            }
            for index in indices
        ]
