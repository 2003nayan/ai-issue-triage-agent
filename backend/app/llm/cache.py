"""Reuse identical LLM responses so repeated reports do not spend quota."""

import hashlib
import json
from collections import OrderedDict
from threading import Lock

from psycopg.types.json import Jsonb


def cache_key(model, prompt_version, messages, schema):
    payload = json.dumps([model, prompt_version, messages, schema], sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


class ResponseCache:
    def __init__(self, max_entries=256):
        self.max_entries = max_entries
        self.entries = OrderedDict()
        self.lock = Lock()

    def get(self, key):
        with self.lock:
            if key in self.entries:
                self.entries.move_to_end(key)
                return self.entries[key]
        return None

    def put(self, key, value):
        with self.lock:
            self.entries[key] = value
            if len(self.entries) > self.max_entries:
                self.entries.popitem(last=False)

    def wrap(self, complete, model, prompt_version):
        def cached(messages, schema):
            key = cache_key(model, prompt_version, messages, schema)
            result = self.get(key)
            if result is None:
                result = complete(messages, schema)
                self.put(key, result)
            return result

        return cached


class DatabaseCache(ResponseCache):
    def __init__(self, pool):
        self.pool = pool

    def get(self, key):
        with self.pool.connection() as connection:
            row = connection.execute("select response from llm_cache where key = %s", (key,)).fetchone()
        return row["response"] if row else None

    def put(self, key, value):
        with self.pool.connection() as connection:
            connection.execute(
                "insert into llm_cache (key, response) values (%s, %s) on conflict (key) do nothing",
                (key, Jsonb(value)),
            )
