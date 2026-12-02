"""Load a prepared .npz search index into Postgres."""

import argparse
import os
from pathlib import Path

import numpy as np

from app.db import create_pool, migrate

from .semantic_search import MODEL


def load(pool, index, repo):
    with np.load(index, allow_pickle=False) as data:
        if data["model"].item() != MODEL:
            raise ValueError("The search index was built with a different model.")
        rows = zip(data["numbers"].tolist(), data["titles"].tolist(), data["reports"].tolist(), data["documents"])
        with pool.connection() as connection:
            repo_id = connection.execute(
                """
                insert into repos (full_name) values (%s)
                on conflict (full_name) do update set full_name = excluded.full_name returning id
                """,
                (repo,),
            ).fetchone()["id"]
            with connection.cursor() as cursor:
                cursor.executemany(
                    """
                    insert into issues (repo_id, number, title, report, embedding) values (%s, %s, %s, %s, %s)
                    on conflict (repo_id, number) do update
                    set title = excluded.title, report = excluded.report, embedding = excluded.embedding
                    """,
                    [(repo_id, number, title, report, vector) for number, title, report, vector in rows],
                )
            return connection.execute("select count(*) as n from issues where repo_id = %s", (repo_id,)).fetchone()["n"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index", type=Path)
    parser.add_argument("--repo", default="microsoft/vscode")
    args = parser.parse_args()
    url = os.environ["DATABASE_URL"]
    migrate(url)
    pool = create_pool(url, max_size=1)
    try:
        print(f"{args.repo} now has {load(pool, args.index, args.repo)} issues")
    finally:
        pool.close()


if __name__ == "__main__":
    main()
