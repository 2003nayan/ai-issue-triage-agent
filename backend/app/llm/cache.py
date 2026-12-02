"""Reuse identical LLM responses so repeated reports do not spend quota."""

import hashlib
import json
from collections import OrderedDict
from threading import Lock


def cache_key(model, prompt_version, messages, schema):
    payload = json.dumps([model, prompt_version, messages, schema], sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def forget(complete, messages, schema):
    """Drop a response that failed validation so a retry asks the model again."""
    discard = getattr(complete, "forget", None)
    if callable(discard):
        discard(messages, schema)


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

    def delete(self, key):
        with self.lock:
            self.entries.pop(key, None)

    def wrap(self, complete, model, prompt_version):
        def cached(messages, schema):
            key = cache_key(model, prompt_version, messages, schema)
            result = self.get(key)
            if result is None:
                result = complete(messages, schema)
                self.put(key, result)
            return result

        cached.forget = lambda messages, schema: self.delete(cache_key(model, prompt_version, messages, schema))
        return cached
