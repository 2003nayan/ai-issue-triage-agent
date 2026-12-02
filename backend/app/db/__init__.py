"""Postgres connection pool and forward-only SQL migrations."""

from pathlib import Path

import psycopg
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

MIGRATIONS = Path(__file__).resolve().parent / "migrations"


def migrate(url):
    with psycopg.connect(url) as connection:
        # Serialise concurrent starts so two processes cannot apply the same file.
        connection.execute("select pg_advisory_xact_lock(724001)")
        connection.execute("create table if not exists schema_migrations (name text primary key)")
        applied = {name for (name,) in connection.execute("select name from schema_migrations")}
        for path in sorted(MIGRATIONS.glob("*.sql")):
            if path.name not in applied:
                connection.execute(path.read_text(encoding="utf-8"))
                connection.execute("insert into schema_migrations (name) values (%s)", (path.name,))


def create_pool(url, max_size=4):
    def configure(connection):
        register_vector(connection)
        connection.commit()

    pool = ConnectionPool(
        url, min_size=1, max_size=max_size, kwargs={"row_factory": dict_row}, configure=configure, open=False
    )
    pool.open(wait=True)
    return pool
