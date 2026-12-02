"""Groq client for schema-constrained judgments."""

import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

URL = "https://api.groq.com/openai/v1/chat/completions"
MODEL = "openai/gpt-oss-120b"


class RateLimitError(RuntimeError):
    def __init__(self, retry_after):
        self.retry_after = retry_after
        super().__init__(f"Groq rate limit reached. Retry after {retry_after} seconds.")


def complete(api_key, messages, schema, *, model=MODEL, name="duplicate_judgment"):
    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0,
        "reasoning_effort": "low",
        "max_completion_tokens": 1024,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": name, "strict": True, "schema": schema},
        },
    }
    request = Request(
        URL,
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "ai-issue-agent/0.1",
        },
    )
    try:
        with urlopen(request, timeout=45) as response:
            result = json.load(response)
    except HTTPError as error:
        if error.code == 429:
            retry_after = error.headers.get("Retry-After", "")
            raise RateLimitError(int(retry_after) if retry_after.isdigit() else 60) from None
        raise RuntimeError(f"Groq request failed with HTTP {error.code}.") from None
    except (URLError, TimeoutError) as error:
        raise RuntimeError("Could not reach Groq.") from error
    except ValueError as error:
        raise RuntimeError("Groq returned an invalid response.") from error
    try:
        choice = result["choices"][0]
        if choice["finish_reason"] != "stop":
            raise ValueError("Incomplete Groq completion")
        return json.loads(choice["message"]["content"])
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise ValueError("Groq did not return a complete response.") from error
