from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest

from app.services import github


@pytest.mark.parametrize("value", [
    "https://github.com/microsoft/vscode",
    "github.com/microsoft/vscode/issues?q=is%3Aopen",
    "https://www.github.com/microsoft/vscode.git",
    " microsoft/vscode ",
])
def test_parse_repo_accepts_urls_and_names(value):
    assert github.parse_repo(value) == "microsoft/vscode"


@pytest.mark.parametrize("value", [
    "https://gitlab.com/a/b", "microsoft", "https://github.com/microsoft", "a/b/c", "owner/..", "-bad/name",
    "https://github.com/../etc",
])
def test_parse_repo_rejects_other_input(value):
    with pytest.raises(ValueError):
        github.parse_repo(value)


def item(number, pull=False):
    issue = {"number": number, "title": f"Issue {number}", "body": None, "state": "open", "created_at": "2026-01-01"}
    return {**issue, "pull_request": {}} if pull else issue


def test_fetch_issues_only_includes_open_issues_and_follows_pages():
    pages = {
        None: ([item(5), {**item(6), "state": "closed"}, item(4, pull=True), item(3)],
               '<https://api.github.com/next>; rel="next"'),
        "https://api.github.com/next": ([item(2), item(1)], ""),
    }
    seen = []

    def fake_get(url, token):
        if url == "https://api.github.com/next":
            return pages[url]
        assert parse_qs(urlsplit(url).query)["state"] == ["open"]
        return pages[None]

    with patch.object(github, "get", fake_get):
        issues, skipped, limited = github.fetch_issues("o/r", 3, on_page=seen.append)
    assert [issue["number"] for issue in issues] == [5, 3, 2]
    assert issues[0]["body"] == ""
    assert (skipped, limited, seen) == (1, False, [2, 3])


def test_issue_repeated_across_shifted_pages_is_kept_once():
    pages = {
        None: ([item(3), item(2)], '<https://api.github.com/next>; rel="next"'),
        "next": ([item(2), item(1)], ""),
    }
    with patch.object(github, "get", lambda url, token: pages["next" if url.endswith("next") else None]):
        issues, _, _ = github.fetch_issues("o/r", 10)
    assert [issue["number"] for issue in issues] == [3, 2, 1]


def test_page_budget_spent_on_pull_requests_marks_result_limited():
    def fake_get(url, token):
        return [item(number, pull=True) for number in range(100)], '<https://api.github.com/next>; rel="next"'

    with patch.object(github, "get", fake_get):
        issues, skipped, limited = github.fetch_issues("o/r", 100)
    assert (issues, skipped, limited) == ([], 600, True)


def test_rate_limit_after_first_page_keeps_partial_results():
    calls = []

    def fake_get(url, token):
        calls.append(url)
        if len(calls) > 1:
            raise github.GitHubRateLimit(0)
        return [item(2), item(1)], '<https://api.github.com/next>; rel="next"'

    with patch.object(github, "get", fake_get):
        issues, _, limited = github.fetch_issues("o/r", 10)
    assert len(issues) == 2 and limited


def test_rate_limit_before_any_issue_raises():
    with patch.object(github, "get", side_effect=github.GitHubRateLimit(0)):
        with pytest.raises(github.GitHubRateLimit):
            github.fetch_issues("o/r", 10)
