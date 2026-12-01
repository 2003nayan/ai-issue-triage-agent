"""Collect GitHub issues and candidate pairs from maintainer comments.

The REST duplicate event identifies the action. The comment supplies the
original issue reference. Review candidate pairs before reporting metrics.
"""

import argparse
import json
import os
import re
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

API = "https://api.github.com"
DUPLICATE_LINE = re.compile(
    r"^[ \t]*Duplicate of[ \t]+"
    r"(#\d+|https://github\.com/[\w.-]+/[\w.-]+/issues/\d+)\.?[ \t\r]*$",
    re.IGNORECASE | re.MULTILINE,
)
MAINTAINERS = {"OWNER", "MEMBER", "COLLABORATOR"}


def pages(path):
    url = API + path
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "issue-triage-agent"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    while url:
        with urlopen(Request(url, headers=headers), timeout=30) as response:
            items = json.load(response)
            links = response.headers.get("Link", "")
        yield from items
        next_page = re.search(r'<(https://api\.github\.com/[^>]+)>; rel="next"', links)
        url = next_page[1] if next_page else None


def duplicate_targets(events, repo):
    """Return maintainer comment targets, respecting explicit unmark events."""
    targets = set()
    for event in events:
        if event["event"] == "unmarked_as_duplicate":
            targets.clear()
        if event["event"] != "commented" or event.get("author_association") not in MAINTAINERS:
            continue
        for reference in DUPLICATE_LINE.findall(event.get("body") or ""):
            if reference.startswith("#"):
                targets.add(int(reference[1:]))
            elif reference.lower().startswith(f"https://github.com/{repo.lower()}/issues/"):
                targets.add(int(reference.rsplit("/", 1)[1]))
    return targets


def collect(repo, limit):
    issues = {}
    for issue in pages(f"/repos/{repo}/issues?state=all&sort=created&direction=desc&per_page=100"):
        if "pull_request" in issue:
            continue
        issues[issue["number"]] = {
            key: issue.get(key) for key in ("number", "title", "body", "created_at", "state_reason")
        }
        if len(issues) == limit:
            break

    pairs = []
    marked = 0
    for issue in issues.values():
        if issue["state_reason"] != "duplicate":
            continue
        marked += 1
        number = issue["number"]
        targets = duplicate_targets(
            pages(f"/repos/{repo}/issues/{number}/timeline?per_page=100"), repo
        )
        if len(targets) != 1:
            continue
        original = issues.get(next(iter(targets)))
        if original and original["created_at"] < issue["created_at"]:
            pairs.append({"duplicate": number, "original": original["number"]})
    return {
        "repository": repo,
        "issues": list(issues.values()),
        "marked_duplicates": marked,
        "pairs": pairs,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", help="GitHub owner/repository")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", args.repository) or args.limit < 1:
        parser.error("Provide owner/repository and a positive limit.")
    try:
        corpus = collect(args.repository, args.limit)
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(corpus, output, ensure_ascii=False, indent=2)
    except HTTPError as error:
        parser.exit(1, f"GitHub request failed with HTTP {error.code}: {error.reason}\n")
    except (URLError, OSError) as error:
        parser.exit(1, f"{error}\n")
    print(
        f'{len(corpus["issues"])} issues, {corpus["marked_duplicates"]} closed as duplicate, '
        f'{len(corpus["pairs"])} usable candidate pairs'
    )


if __name__ == "__main__":
    main()
