"""Rank older issues by cosine similarity over local FastEmbed vectors."""

import sys

import numpy as np
from fastembed import TextEmbedding

if __package__:
    from .evaluate import issue_text
else:
    from evaluate import issue_text

MODEL = "BAAI/bge-small-en-v1.5"


def unit_vectors(vectors):
    matrix = np.asarray(list(vectors), dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix / np.maximum(norms, np.finfo(np.float32).tiny)


def report_progress(vectors, total, label):
    print(f"{label}: 0/{total} done, {total} remaining", file=sys.stderr, flush=True)
    for count, vector in enumerate(vectors, start=1):
        if count == 1 or count % 100 == 0 or count == total:
            print(
                f"{label}: {count}/{total} done ({count / total:.0%}), {total - count} remaining",
                file=sys.stderr,
                flush=True,
            )
        yield vector


def embed_documents(model, texts):
    # Batch reports of similar length to reduce padding work during indexing.
    order = sorted(range(len(texts)), key=lambda index: len(texts[index]))
    passages = model.passage_embed((texts[index] for index in order), batch_size=16)
    documents = unit_vectors(report_progress(passages, len(texts), "Indexing issues"))
    output = np.empty_like(documents)
    output[order] = documents
    return output


class SemanticSearch:
    def __init__(self, issues, query_numbers, cache_dir=None):
        self.issues = issues
        self.numbers = sorted(issues)
        self.dates = np.array([issues[number]["created_at"] for number in self.numbers])
        print(f"Loading {MODEL}…", file=sys.stderr, flush=True)
        model = TextEmbedding(MODEL, cache_dir=cache_dir, threads=4)
        self.documents = embed_documents(model, [issue_text(issues[n]) for n in self.numbers])
        query_numbers = list(dict.fromkeys(query_numbers))
        queries = model.query_embed(
            (issue_text(issues[number]) for number in query_numbers), batch_size=32
        )
        vectors = unit_vectors(report_progress(queries, len(query_numbers), "Embedding queries"))
        self.queries = dict(zip(query_numbers, vectors, strict=True))

    def search(self, number, limit=10):
        eligible = np.flatnonzero(self.dates < self.issues[number]["created_at"])
        scores = self.documents @ self.queries[number]
        ranked = eligible[np.argsort(-scores[eligible], kind="stable")[:limit]]
        return [self.numbers[index] for index in ranked]
