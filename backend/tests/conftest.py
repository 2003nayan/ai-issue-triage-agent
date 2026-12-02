import os

import psycopg
import pytest

from app.db import create_pool, migrate

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")


@pytest.fixture
def pool():
    if not TEST_DATABASE_URL:
        pytest.skip("Set TEST_DATABASE_URL to run database tests")
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as connection:
        connection.execute("drop schema public cascade")
        connection.execute("create schema public")
    migrate(TEST_DATABASE_URL)
    pool = create_pool(TEST_DATABASE_URL, max_size=2)
    yield pool
    pool.close()


@pytest.fixture(autouse=True)
def reset_visitor_limits():
    from app import main

    main.visitors.recent.clear()
