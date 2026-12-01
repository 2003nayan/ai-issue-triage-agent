"""Regression checks for the initial retrieval baseline."""

import unittest
from unittest.mock import patch

from scripts.collect_vscode import duplicate_targets as vscode_targets
from scripts.evaluate import KeywordSearch, evaluate, issue_terms
from scripts.ingest import collect, duplicate_targets


def issue(number, title, body=None):
    return {
        "number": number,
        "title": title,
        "body": body,
        "created_at": f"2025-01-{number:02d}T00:00:00Z",
    }


class RetrievalTests(unittest.TestCase):
    def test_search_uses_only_older_issues(self):
        search = KeywordSearch([
            issue(1, "OAuth callback fails"),
            issue(2, "Dark theme"),
            issue(3, "OAuth callback fails"),
            issue(4, "OAuth callback fails"),
        ])
        self.assertEqual(search.search(3), [1])
        self.assertEqual(evaluate(search, [{"duplicate": 3, "original": 1}]), {
            "queries": 1,
            "recall_at_5": 1.0,
            "recall_at_10": 1.0,
            "mrr_at_10": 1.0,
        })
        self.assertIsNone(evaluate(search, [])["recall_at_5"])

    def test_normalization_removes_duplicate_references_and_logs(self):
        self.assertEqual(
            issue_terms(issue(1, "OAuth #12", "<!-- template --> ```logs``` https://github.com/o/r/issues/12")),
            {"oauth": 1},
        )


class IngestionTests(unittest.TestCase):
    def test_vscode_targets_support_bot_replies_and_multiline_commands(self):
        comments = [
            {
                "author": {"login": "vs-code-engineering"},
                "authorAssociation": "CONTRIBUTOR",
                "body": "This issue was closed automatically as a duplicate of #15.",
            },
            {
                "author": {"login": "maintainer"},
                "authorAssociation": "MEMBER",
                "body": "/duplicate\n\nhttps://github.com/microsoft/vscode/issues/15",
            },
            {
                "author": {"login": "reporter"},
                "authorAssociation": "NONE",
                "body": "Duplicate of #16",
            },
        ]
        self.assertEqual(vscode_targets(comments), {15})

    def test_duplicate_targets_ignore_untrusted_comments_and_other_repos(self):
        events = [
            {"event": "commented", "author_association": "MEMBER", "body": "Duplicate of #1"},
            {"event": "unmarked_as_duplicate"},
            {"event": "commented", "author_association": "NONE", "body": "Duplicate of #2"},
            {"event": "commented", "author_association": "OWNER", "body": "Duplicate of https://github.com/other/repo/issues/3"},
            {"event": "commented", "author_association": "COLLABORATOR", "body": "Duplicate of #4."},
        ]
        self.assertEqual(duplicate_targets(events, "owner/repo"), {4})

    @patch("scripts.ingest.pages")
    def test_collect_excludes_pull_requests_and_out_of_snapshot_targets(self, pages):
        pages.side_effect = [
            [
                dict(issue(5, "PR"), pull_request={}),
                dict(issue(4, "Missing original"), state_reason="duplicate"),
                dict(issue(3, "Duplicate"), state_reason="duplicate"),
                issue(1, "Original"),
            ],
            [{"event": "commented", "author_association": "MEMBER", "body": "Duplicate of #2"}],
            [{"event": "commented", "author_association": "MEMBER", "body": "Duplicate of #1"}],
        ]
        snapshot = collect("owner/repo", 3)
        self.assertEqual(len(snapshot["issues"]), 3)
        self.assertEqual(snapshot["marked_duplicates"], 2)
        self.assertEqual(snapshot["pairs"], [{"duplicate": 3, "original": 1}])
