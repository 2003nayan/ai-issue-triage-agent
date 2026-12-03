"""Read public GitHub issues for repository analysis."""

import json
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

API = "https://api.github.com"
REPO_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
REPO_URL = re.compile(r"^(?:https?://)?(?:www\.)?github\.com/([^/\s?#]+/[^/\s?#]+?)(?:\.git)?(?:[/?#].*)?$")
NEXT_PAGE = re.compile(r'<(https://api\.github\.com/[^>]+)>; rel="next"')


class GitHubError(RuntimeError):
    """A problem the person who asked for the analysis can act on."""


class GitHubRateLimit(GitHubError):
    def __init__(self, reset_at):
        self.reset_at = reset_at
        when = time.strftime("%H:%M UTC", time.gmtime(reset_at))
        super().__init__(f"GitHub's API rate limit was reached. Try again after {when}.")


def parse_repo(value):
    """Return owner/name from a GitHub URL or owner/name string, or raise ValueError."""
    value = value.strip()
    match = REPO_URL.match(value)
    name = match[1] if match else value
    if not REPO_NAME.match(name) or name.split("/")[1] in {".", ".."}:
        raise ValueError("Enter a GitHub repository such as https://github.com/owner/name.")
    return name


def get(url, token):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "ai-issue-triage-agent"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        with urlopen(Request(url, headers=headers), timeout=30) as response:
            return json.load(response), response.headers.get("Link", "")
    except HTTPError as error:
        if error.code in (403, 429) and error.headers.get("X-RateLimit-Remaining") == "0":
            raise GitHubRateLimit(int(error.headers.get("X-RateLimit-Reset") or time.time() + 3600)) from None
        if error.code == 401:
            raise RuntimeError("GitHub rejected the configured token.") from None
        if error.code == 404:
            raise GitHubError("Repository not found. Check the link; private repositories are not supported.") from None
        if error.code == 410:
            raise GitHubError("Issues are disabled for this repository.") from None
        raise RuntimeError(f"GitHub request failed with HTTP {error.code}.") from None
    except (URLError, TimeoutError) as error:
        raise RuntimeError("Could not reach GitHub.") from error
    except ValueError:
        raise RuntimeError("GitHub returned an invalid response.") from None


def fetch_repo(name, token=None):
    repo, _ = get(f"{API}/repos/{name}", token)
    if repo.get("private"):
        raise GitHubError("Private repositories are not supported.")
    if not repo.get("has_issues", True):
        raise GitHubError("Issues are disabled for this repository.")
    return repo


def fetch_issues(name, limit, token=None, on_page=None):
    """Return up to `limit` newest open issues, the skipped PR count, and whether the fetch ended early."""
    query = urlencode({"state": "open", "sort": "created", "direction": "desc", "per_page": 100})
    url = f"{API}/repos/{name}/issues?{query}"
    issues, skipped, seen = [], 0, set()
    # Pull requests share the issues endpoint, so allow extra pages for PR-heavy repositories.
    pages_left = limit // 100 * 3 + 3
    while url and len(issues) < limit and pages_left:
        try:
            items, links = get(url, token)
        except GitHubRateLimit:
            if not issues:
                raise
            return issues, skipped, True
        for item in items:
            if "pull_request" in item:
                skipped += 1
            elif item["state"] == "open" and len(issues) < limit and item["number"] not in seen:
                seen.add(item["number"])
                issues.append({
                    "number": item["number"],
                    "title": item["title"],
                    "body": item.get("body") or "",
                    "state": item["state"],
                    "created_at": item["created_at"],
                })
        if on_page:
            on_page(len(issues))
        next_page = NEXT_PAGE.search(links)
        url = next_page[1] if next_page else None
        pages_left -= 1
    return issues, skipped, bool(url) and len(issues) < limit
