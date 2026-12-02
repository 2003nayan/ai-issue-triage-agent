"""Cover the judge's decisions and its handling of invalid model output."""

import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from app.services.judge import judge_issue
from scripts import judge_issue as cli
from scripts.evaluate_judge import score


class JudgeTests(unittest.TestCase):
    def test_short_title_without_details_skips_model_call(self):
        complete = Mock()
        result = judge_issue(
            {"number": 2, "report": "Chat Window Crash\n \n"},
            [{"number": 1, "report": "The chat window crashes after opening a new tab."}],
            complete,
        )
        self.assertEqual(result["verdict"], "unsure")
        self.assertIn("what triggered it", result["reason"])
        complete.assert_not_called()

    def test_evaluation_distinguishes_retrieval_misses_and_wrong_judgments(self):
        cases = [
            {"original": 1, "candidates": [{"number": 1}, {"number": 2}]},
            {"original": 3, "candidates": [{"number": 4}]},
            {"original": 5, "candidates": [{"number": 5}, {"number": 6}]},
        ]
        judgments = [
            {"verdict": "duplicate", "duplicate_of": 1},
            {"verdict": "unsure", "duplicate_of": None},
            {"verdict": "duplicate", "duplicate_of": 6},
        ]
        self.assertEqual(score(cases, judgments), {
            "cases": 3,
            "original_in_top_five": 2,
            "correct_original": 1,
            "wrong_duplicate": 1,
            "unsure": 1,
            "new": 0,
        })

    def test_cli_passes_only_older_matches_to_model(self):
        issues = [
            {"number": 1, "title": "Login callback fails", "created_at": "2025-01-01", "body": "HTTP 500 after sign-in."},
            {"number": 2, "title": "Login callback fails", "created_at": "2025-01-02", "body": "HTTP 500 after sign-in."},
            {"number": 3, "title": "Login callback fails", "created_at": "2025-01-03", "body": "HTTP 500 after sign-in."},
        ]
        response = {
            "verdict": "duplicate", "duplicate_of": 1, "reason": "Both report the same failure.",
            "issue_quote": "Login callback fails", "candidate_quote": "Login callback fails",
        }
        output = StringIO()
        with tempfile.TemporaryDirectory() as folder:
            snapshot = Path(folder) / "issues.json"
            snapshot.write_text(json.dumps({"issues": issues}), encoding="utf-8")
            with (
                patch("sys.argv", ["judge_issue", str(snapshot), "--issue", "2", "--search", "keyword"]),
                patch.dict("os.environ", {"GROQ_API_KEY": "fake"}),
                patch.object(cli, "complete", return_value=response) as complete,
                redirect_stdout(output),
            ):
                cli.main()
        messages = complete.call_args.args[1]
        self.assertEqual(json.loads(messages[1]["content"])["candidates"], [
            {"number": 1, "report": "Login callback fails\nHTTP 500 after sign-in."},
        ])
        self.assertEqual(json.loads(output.getvalue()), {"issue": 2, "candidates": [1], **response})

    def test_accepts_llm_decision_for_similar_but_different_issues(self):
        response = {
            "verdict": "new", "duplicate_of": None, "reason": "The errors affect different operations.",
            "issue_quote": None, "candidate_quote": None,
        }
        complete = Mock(return_value=response)
        result = judge_issue(
            {"number": 2, "report": "Login callback times out\nAfter SSO redirects."},
            [{"number": 1, "report": "Logging out times out"}],
            complete,
        )
        self.assertEqual(result, response)

    def test_retries_invalid_target_then_returns_unsure(self):
        complete = Mock(return_value={
            "verdict": "duplicate", "duplicate_of": 99, "reason": "Same issue.",
            "issue_quote": "Same issue", "candidate_quote": "Same issue",
        })
        result = judge_issue({"number": 2, "report": "Login fails\nHTTP 500 after sign-in."}, [{"number": 1}], complete)
        self.assertEqual(complete.call_count, 2)
        self.assertEqual(result["verdict"], "unsure")
        self.assertIsNone(result["duplicate_of"])

    def test_retry_tells_model_why_quotes_were_rejected(self):
        joined = {
            "verdict": "duplicate", "duplicate_of": 1, "reason": "Same 413 error.",
            "issue_quote": "status 413\nGot 413", "candidate_quote": "status 413\nGot 413",
        }
        exact = {**joined, "issue_quote": "status 413", "candidate_quote": "status 413"}
        complete = Mock(side_effect=[joined, exact])
        result = judge_issue(
            {"number": 2, "report": "Index fails\n10:01 status 413\n10:02 Got 413"},
            [{"number": 1, "report": "status 413 body: too large\n10:00 Got 413"}],
            complete,
        )
        self.assertEqual(result, exact)
        retry_messages = complete.call_args_list[1].args[0]
        self.assertEqual(retry_messages[-2]["role"], "assistant")
        self.assertIn("exact evidence", retry_messages[-1]["content"])

    def test_no_matches_skips_model_call(self):
        complete = Mock()
        self.assertEqual(judge_issue({"number": 1, "report": "Login fails\nHTTP 500 after sign-in."}, [], complete)["verdict"], "unsure")
        complete.assert_not_called()

    def test_rejects_evidence_invented_for_a_retrieved_candidate(self):
        complete = Mock(return_value={
            "verdict": "duplicate", "duplicate_of": 1, "reason": "Both fail during login.",
            "issue_quote": "Login fails", "candidate_quote": "Login fails",
        })
        result = judge_issue(
            {"number": 2, "report": "Login fails\nHTTP 500 after sign-in."},
            [{"number": 1, "report": "Logout fails"}],
            complete,
        )
        self.assertEqual(complete.call_count, 2)
        self.assertEqual(result["verdict"], "unsure")
