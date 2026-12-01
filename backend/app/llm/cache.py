"""Reuse identical LLM responses so repeated reports do not spend quota."""

import hashlib
import json
from collections import OrderedDict
from threading import Lock


class ResponseCache:
    def __init__(self, max_entries=256):
        self.max_entries = max_entries
        self.entries = OrderedDict()
        self.lock = Lock()

    def wrap(self, complete, model, prompt_version):
        def cached(messages, schema):
            payload = json.dumps([model, prompt_version, messages, schema], sort_keys=True)
            key = hashlib.sha256(payload.encode()).hexdigest()
            with self.lock:
                if key in self.entries:
                    self.entries.move_to_end(key)
                    return self.entries[key]
            result = complete(messages, schema)
            with self.lock:
                self.entries[key] = result
                if len(self.entries) > self.max_entries:
                    self.entries.popitem(last=False)
            return result

        return cached
