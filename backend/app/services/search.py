"""Rank stored issues by cosine similarity with pgvector."""

from threading import Lock

from fastembed import TextEmbedding

from scripts.semantic_search import MODEL, unit_vectors


class Embedder:
    def __init__(self, cache_dir=None):
        self.model = TextEmbedding(MODEL, cache_dir=cache_dir, threads=4)
        self.lock = Lock()

    def query(self, text):
        with self.lock:
            return unit_vectors(self.model.query_embed([text]))[0]


class IssueSearch:
    def __init__(self, pool, embedder, repo):
        self.pool = pool
        self.embedder = embedder
        self.repo = repo

    def search(self, report, limit=5):
        vector = self.embedder.query(report)
        with self.pool.connection() as connection:
            rows = connection.execute(
                """
                select i.number, i.title, i.report
                from issues i join repos r on r.id = i.repo_id
                where r.full_name = %s and i.embedding is not null
                order by i.embedding <=> %s
                limit %s
                """,
                (self.repo, vector, limit),
            ).fetchall()
        return [dict(row) for row in rows]
