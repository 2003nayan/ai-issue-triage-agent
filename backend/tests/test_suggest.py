"""Cover triage suggestions and their validation of model output."""

import unittest
from unittest.mock import Mock

from app.llm.cache import ResponseCache
from app.services.suggest import sparse_report_suggestion, suggest_triage

CANDIDATES = [{"number": 10, "title": "Terminal freezes on resize"}, {"number": 11, "title": "Terminal flickers"}]
DUPLICATE = {"verdict": "duplicate", "duplicate_of": 10, "reason": "Same freeze on resize."}
NEW = {"verdict": "new", "duplicate_of": None, "reason": "Different symptom."}


def response(**overrides):
    return {"type": "bug", "priority": "medium", "labels": ["terminal"], "reply": "Thanks for the report.", **overrides}


class SuggestTests(unittest.TestCase):
    def test_duplicate_adds_type_and_duplicate_labels(self):
        complete = Mock(return_value=response(reply="Thanks! This looks like #10.", labels=["terminal", "terminal"]))
        result = suggest_triage("Terminal freezes\nWhen resizing.", DUPLICATE, CANDIDATES, complete)
        self.assertEqual(result, {
            "type": "bug", "priority": "medium", "labels": ["bug", "duplicate", "terminal"],
            "reply": "Thanks! This looks like #10.",
        })
        complete.assert_called_once()

    def test_duplicate_reply_must_reference_original(self):
        complete = Mock(return_value=response(reply="Thanks for the report."))
        self.assertIsNone(suggest_triage("Terminal freezes\nWhen resizing.", DUPLICATE, CANDIDATES, complete))
        self.assertEqual(complete.call_count, 2)

    def test_rejects_unknown_issue_numbers_and_links(self):
        for reply in (
            "See #999 for details.", "See https://example.com for a fix.", "See [the fix](../pull/1).",
            "See [the fix][1].\n\n[1]: ../pull/1", "See <a href='/x'>this</a>.",
            "Email <help@example.com>.", "Email help@example.com.", "See <mailto:help@example.com>.",
        ):
            complete = Mock(return_value=response(reply=reply))
            self.assertIsNone(suggest_triage("Terminal flickers\nOn Linux.", NEW, CANDIDATES, complete))

    def test_allows_plain_text_comparisons(self):
        reply = "Thanks @octocat! Does this happen on VS Code <v1.96, or with typescript@5.7.3 and @types/node@18.0.0-beta?"
        complete = Mock(return_value=response(reply=reply))
        self.assertEqual(suggest_triage("Terminal flickers\nOn Linux.", NEW, CANDIDATES, complete)["reply"], reply)

    def test_retry_skips_cached_invalid_response(self):
        complete = Mock(side_effect=[response(reply="See #999."), response(), response(reply="Ignored.")])
        cached = ResponseCache().wrap(complete, "model", "suggest_v1")
        for _ in range(2):
            result = suggest_triage("Terminal flickers\nOn Linux.", NEW, CANDIDATES, cached)
            self.assertEqual(result["reply"], "Thanks for the report.")
        self.assertEqual(complete.call_count, 2)

    def test_rejects_labels_outside_allowed_list(self):
        complete = Mock(side_effect=[response(labels=["urgent"]), response(labels=["editor", "git", "search", "chat"])])
        result = suggest_triage("Terminal flickers\nOn Linux.", NEW, CANDIDATES, complete)
        self.assertEqual(result["labels"], ["bug", "editor", "git", "search"])

    def test_sparse_suggestion_requests_details(self):
        result = sparse_report_suggestion()
        self.assertEqual(result["labels"], ["info-needed"])
        self.assertIn("VS Code version", result["reply"])

    def test_cache_reuses_identical_requests(self):
        complete = Mock(return_value={"ok": True})
        cached = ResponseCache(max_entries=1).wrap(complete, "model", "v1")
        self.assertEqual(cached([{"role": "user", "content": "a"}], {}), {"ok": True})
        cached([{"role": "user", "content": "a"}], {})
        cached([{"role": "user", "content": "b"}], {})
        cached([{"role": "user", "content": "a"}], {})
        self.assertEqual(complete.call_count, 3)
