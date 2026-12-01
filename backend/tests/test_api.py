"""Cover the demo endpoint with a fake search index and LLM."""

import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import main
from app.llm.cache import ResponseCache

CANDIDATES = [{"number": 10, "title": "Terminal freezes on resize", "report": "Terminal freezes on resize\nThe UI hangs."}]


class FakeSearch:
    def search(self, report, limit=5):
        return CANDIDATES


def fake_complete(api_key, messages, schema, **options):
    if options.get("name") == "triage_suggestion":
        return {"type": "bug", "priority": "high", "labels": ["terminal"], "reply": "Thanks! This matches #10."}
    return {
        "verdict": "duplicate", "duplicate_of": 10, "reason": "Both freeze on resize.",
        "issue_quote": "Terminal freezes on resize", "candidate_quote": "Terminal freezes on resize",
    }


class DemoApiTests(unittest.TestCase):
    def setUp(self):
        main.app.state.search = FakeSearch()
        main.app.state.cache = ResponseCache()
        self.client = TestClient(main.app)

    def test_returns_judgment_and_suggestion(self):
        with patch.dict("os.environ", {"GROQ_API_KEY": "fake"}), patch.object(main, "complete", fake_complete):
            body = self.client.post("/api/demo/triage", json={
                "title": "Terminal freezes on resize", "description": "The whole window stops responding.",
            }).json()
        self.assertEqual(body["judgment"]["duplicate_of"], 10)
        self.assertEqual(body["suggestion"]["labels"], ["bug", "duplicate", "terminal"])
        self.assertEqual(body["matches"], [{"number": 10, "title": "Terminal freezes on resize"}])

    def test_without_api_key_returns_matches_only(self):
        with patch.dict("os.environ", {}, clear=True):
            body = self.client.post("/api/demo/triage", json={
                "title": "Terminal freezes on resize", "description": "The whole window stops responding.",
            }).json()
        self.assertFalse(body["judge_available"])
        self.assertIsNone(body["suggestion"])
        self.assertEqual(len(body["matches"]), 1)

    def test_sparse_report_gets_detail_request(self):
        body = self.client.post("/api/demo/triage", json={"title": "Terminal broken"}).json()
        self.assertEqual(body["suggestion"]["labels"], ["info-needed"])
        self.assertEqual(body["matches"], [])
