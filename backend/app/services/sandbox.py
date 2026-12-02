"""Read and write issues in the sandbox repository, and verify its webhooks."""

import hashlib
import hmac
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from app.services import github

MAX_SYNC_PAGES = 3
# Bare `#123` points at the corpus repository, not the sandbox.
CORPUS_REFERENCE = re.compile(r"(?<![\w/`#])#(\d+)\b")
FOOTER = "\n\n<sub>Drafted by the AI issue triage agent and approved by a maintainer.</sub>"


def verify_signature(secret, body, header):
    """Check GitHub's X-Hub-Signature-256 header against the shared webhook secret."""
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header)


def open_issues(repo, token):
    """Return open issues, newest first, excluding pull requests."""
    query = urlencode({"state": "open", "sort": "created", "direction": "desc", "per_page": 100})
    url = f"{github.API}/repos/{repo}/issues?{query}"
    issues = []
    for _ in range(MAX_SYNC_PAGES):
        items, links = github.get(url, token)
        issues += [item for item in items if "pull_request" not in item]
        next_page = github.NEXT_PAGE.search(links)
        if not next_page:
            break
        url = next_page[1]
    return issues


def send(method, path, token, payload):
    request = Request(
        f"{github.API}{path}",
        data=json.dumps(payload).encode(),
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "ai-issue-triage-agent",
        },
    )
    try:
        with urlopen(request, timeout=30) as response:
            return json.load(response)
    except HTTPError as error:
        if error.code in (401, 403, 404):
            raise github.GitHubError(
                f"GitHub refused the change (HTTP {error.code}). Check that the sandbox token has Issues: Read and write."
            ) from None
        raise github.GitHubError(f"GitHub request failed with HTTP {error.code}.") from None
    except (URLError, TimeoutError) as error:
        raise github.GitHubError("Could not reach GitHub.") from error
    except ValueError:
        raise github.GitHubError("GitHub returned an invalid response.") from None


def run_marker(run_id):
    return f"<!-- triage-run:{run_id} -->"


def comment_body(reply, corpus_repo, run_id):
    """Write corpus issues as code, so GitHub neither links them to sandbox issues nor notifies the corpus repo."""
    qualified = re.compile(rf"(?<![\w/`#.-]){re.escape(corpus_repo)}#(\d+)\b", re.IGNORECASE)
    reply = qualified.sub(lambda match: f"`{corpus_repo}#{match[1]}`", reply.strip())
    return CORPUS_REFERENCE.sub(lambda match: f"`{corpus_repo}#{match[1]}`", reply) + FOOTER + run_marker(run_id)


def find_comment(repo, number, run_id, token):
    """Return the URL of a comment already posted for this run, for example before a response timed out.

    Only the token's own comments count, so a commenter who copies the marker cannot pose as the posted reply.
    """
    login = github.get(f"{github.API}/user", token)[0]["login"]
    url = f"{github.API}/repos/{repo}/issues/{number}/comments?per_page=100"
    for _ in range(MAX_SYNC_PAGES):
        items, links = github.get(url, token)
        for item in items:
            if (item.get("user") or {}).get("login") == login and run_marker(run_id) in (item.get("body") or ""):
                return item["html_url"]
        next_page = github.NEXT_PAGE.search(links)
        if not next_page:
            return None
        url = next_page[1]
    return None


def add_labels(repo, number, labels, token):
    if labels:
        send("POST", f"/repos/{repo}/issues/{number}/labels", token, {"labels": labels})


def post_comment(repo, number, body, token):
    return send("POST", f"/repos/{repo}/issues/{number}/comments", token, {"body": body})["html_url"]
