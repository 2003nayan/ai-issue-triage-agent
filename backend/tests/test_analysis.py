from unittest.mock import Mock, patch

import numpy as np

from app.llm.groq import RateLimitError
from app.services import analysis


def issue(number, title, body="The editor stops responding after the update and needs a restart.", day=1):
    return {"number": number, "title": title, "body": body, "state": "open", "created_at": f"2026-01-{day:02d}"}


def unit(*values):
    vector = np.array(values, dtype=np.float32)
    return vector / np.linalg.norm(vector)


class FakeEmbedder:
    def __init__(self, vectors):
        self.vectors = vectors

    def passages(self, texts, on_progress=None):
        on_progress(len(texts))
        return np.stack([self.vectors[text.split("\n")[0]] for text in texts])


def test_groups_use_the_earliest_issue_and_do_not_chain():
    issues = [issue(3, "c", day=3), issue(1, "a", day=1), issue(2, "b", day=2), issue(4, "d", day=4)]
    # b is close to a; c is close to b but not to a, so it starts its own group instead of chaining.
    angle = np.radians(20)
    vectors = np.stack([
        unit(np.cos(2 * angle), np.sin(2 * angle)), unit(1, 0), unit(np.cos(angle), np.sin(angle)), unit(0.999, 0.04),
    ])
    groups = analysis.group_issues(issues, vectors)
    assert len(groups) == 1
    assert groups[0]["canonical"]["number"] == 1
    assert [member["number"] for member in groups[0]["members"]] == [4, 2]
    assert groups[0]["members"][0]["tier"] == "near_identical"
    assert groups[0]["members"][1]["tier"] == "similar"


def test_analyze_counts_groups_and_skips_sparse_reports():
    issues = [issue(1, "Crash"), issue(2, "Crash again", day=2), issue(3, "Theme"), issue(4, "help", body="")]
    embedder = FakeEmbedder({"Crash": unit(1, 0), "Crash again": unit(1, 0.05), "Theme": unit(0, 1)})
    progress = Mock()
    result = analysis.analyze("o/r", issues, 2, False, embedder, None, progress)
    assert result["analyzed"] == 4 and result["too_short"] == 1 and result["skipped_pull_requests"] == 2
    assert (result["groups_count"], result["grouped_issues"], result["possible_duplicates"]) == (1, 2, 1)
    assert result["near_identical"] == 1 and result["unique_issues"] == 1
    assert result["confirmed_same_problem"] is None
    progress.assert_any_call("embedding", 3, 3)


def test_summary_is_validated_and_counts_confirmed_issues():
    issues = [issue(1, "Crash"), issue(2, "Crash again", day=2), issue(3, "Crash once more", day=3)]
    embedder = FakeEmbedder({"Crash": unit(1, 0), "Crash again": unit(1, 0.05), "Crash once more": unit(1, 0.1)})
    complete = Mock(side_effect=[
        {"summary": "See https://evil.example", "same_problem": [1, 2], "low_detail": False},
        {"summary": "The editor hangs after updating.", "same_problem": [1, 2], "low_detail": False},
    ])
    result = analysis.analyze("o/r", issues, 0, False, embedder, complete)
    group = result["groups"][0]
    assert group["summary"] == "The editor hangs after updating."
    assert group["same_problem"] == [1, 2]
    assert result["checked_groups"] == 1 and result["confirmed_same_problem"] == 1


def test_summary_rejects_issues_outside_the_group():
    group = {"canonical": {"number": 1}, "members": [{"number": 2}]}
    complete = Mock(return_value={"summary": "Same crash.", "same_problem": [1, 99], "low_detail": False})
    assert analysis.summarize_group(group, {1: "a", 2: "b"}, complete) is None
    assert complete.call_count == 2


def test_long_rate_limit_stops_summaries_but_keeps_groups():
    issues = [issue(1, "Crash"), issue(2, "Crash again", day=2)]
    embedder = FakeEmbedder({"Crash": unit(1, 0), "Crash again": unit(1, 0.05)})
    complete = Mock(side_effect=RateLimitError(600))
    result = analysis.analyze("o/r", issues, 0, False, embedder, complete)
    assert result["groups_count"] == 1 and result["checked_groups"] == 0
    assert "summary" not in result["groups"][0]


def test_repeated_short_rate_limits_stop_summaries():
    issues = [issue(1, "Crash"), issue(2, "Crash again", day=2)]
    embedder = FakeEmbedder({"Crash": unit(1, 0), "Crash again": unit(1, 0.05)})
    complete = Mock(side_effect=RateLimitError(0))
    with patch.object(analysis.time, "sleep") as sleep:
        result = analysis.analyze("o/r", issues, 0, False, embedder, complete)
    assert result["checked_groups"] == 0
    assert complete.call_count == analysis.MAX_RATE_LIMIT_RETRIES + 1 and sleep.call_count == analysis.MAX_RATE_LIMIT_RETRIES


def test_low_detail_groups_are_listed_last_and_not_confirmed():
    issues = [issue(1, "Crash"), issue(2, "Crash again", day=2), issue(3, "Bug"), issue(4, "Bug report", day=4),
              issue(5, "Bug list", day=5)]
    embedder = FakeEmbedder({"Crash": unit(1, 0), "Crash again": unit(1, 0.05), "Bug": unit(0, 1),
                             "Bug report": unit(0.05, 1), "Bug list": unit(0.04, 1)})

    def complete(messages, schema):
        if '"number": 3' in messages[1]["content"]:
            return {"summary": "Empty bug templates.", "same_problem": [3, 4, 5], "low_detail": True}
        return {"summary": "The app crashes.", "same_problem": [1, 2], "low_detail": False}

    result = analysis.analyze("o/r", issues, 0, False, embedder, complete)
    assert [group["canonical"]["number"] for group in result["groups"]] == [1, 3]
    assert result["groups"][1]["same_problem"] == []
    assert result["low_detail_groups"] == 1 and result["confirmed_same_problem"] == 1
