"""Cover the sandbox flow: webhook or sync, triage with a fake LLM, then review and approved posting."""

import hashlib
import hmac
import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import main, worker
from app.llm.cache import DatabaseCache
from app.services import github, sandbox
from tests.test_api import FakeSearch, fake_complete

SECRET = "webhook-secret"
ADMIN = {"Authorization": "Bearer admin-token"}
ISSUE = {"number": 7, "title": "Terminal freezes on resize", "body": "The whole window stops responding.",
         "state": "open", "created_at": "2026-12-01T10:00:00Z"}


def signed(payload, delivery="d-1", event="issues", secret=SECRET):
    body = json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return {"content": body, "headers": {
        "X-Hub-Signature-256": signature, "X-GitHub-Delivery": delivery, "X-GitHub-Event": event,
    }}


def opened(repo="owner/sandbox", **issue):
    return {"action": "opened", "repository": {"full_name": repo}, "issue": {**ISSUE, **issue}}


@pytest.fixture
def client(pool):
    main.app.state.pool = pool
    main.app.state.search = FakeSearch()
    main.app.state.cache = DatabaseCache(pool)
    env = {"GITHUB_WEBHOOK_SECRET": SECRET, "TRIAGE_ADMIN_TOKEN": "admin-token",
           "SANDBOX_GITHUB_TOKEN": "sandbox-token", "GROQ_API_KEY": "fake"}
    with patch.object(main, "SANDBOX_REPO", "owner/sandbox"), patch.dict("os.environ", env), \
            patch("app.llm.groq.complete", fake_complete):
        yield TestClient(main.app)


def triage_all(pool):
    while worker.run_once(pool, lambda job: main.process_job(main.app, job)):
        pass


def pending_run(client, pool):
    client.post("/webhooks/github", **signed(opened()))
    triage_all(pool)
    return client.get("/api/runs", headers=ADMIN).json()["runs"][0]


def test_signature_check():
    body = b'{"a": 1}'
    good = "sha256=" + hmac.new(b"s", body, hashlib.sha256).hexdigest()
    assert sandbox.verify_signature("s", body, good)
    assert not sandbox.verify_signature("s", body + b" ", good)
    assert not sandbox.verify_signature("", body, good)
    assert not sandbox.verify_signature("s", body, None)


def test_comment_names_corpus_issues_as_code():
    body = sandbox.comment_body("Same as #10 and `#11`; see owner/x#12.", "microsoft/vscode", "run-1")
    assert body.startswith("Same as `microsoft/vscode#10` and `#11`; see owner/x#12.")
    assert body.endswith(sandbox.run_marker("run-1"))


def test_comment_writes_qualified_corpus_references_as_code():
    body = sandbox.comment_body("Dup of Microsoft/VSCode#10, not `microsoft/vscode#11`.", "microsoft/vscode", "run-1")
    assert body.startswith("Dup of `microsoft/vscode#10`, not `microsoft/vscode#11`.")


def test_webhook_rejects_bad_signatures(client):
    request = signed(opened(), secret="wrong")
    assert client.post("/webhooks/github", **request).status_code == 401


def test_webhook_queues_each_delivery_once(client, pool):
    assert client.post("/webhooks/github", **signed(opened())).json() == {"status": "queued"}
    assert client.post("/webhooks/github", **signed(opened())).json() == {"status": "duplicate"}
    assert client.post("/webhooks/github", **signed(opened(), delivery="d-2")).json() == {"status": "already queued"}
    with pool.connection() as connection:
        assert connection.execute("select count(*) as n from jobs where kind = 'sandbox'").fetchone()["n"] == 1


@pytest.mark.parametrize("payload, event", [
    (opened(repo="microsoft/vscode"), "issues"),
    (opened(pull_request={}), "issues"),
    ({**opened(), "action": "edited"}, "issues"),
    (opened(), "issue_comment"),
])
def test_webhook_ignores_other_repos_and_events(client, payload, event):
    assert client.post("/webhooks/github", **signed(payload, event=event)).json() == {"status": "ignored"}


def test_review_queue_requires_the_admin_token(client):
    assert client.get("/api/runs").status_code == 401
    assert client.get("/api/runs", headers={"Authorization": "Bearer nope"}).status_code == 401
    with patch.dict("os.environ", {"TRIAGE_ADMIN_TOKEN": ""}):
        assert client.get("/api/runs", headers=ADMIN).status_code == 503


def test_sync_queues_missed_issues(client, pool):
    with patch("app.services.sandbox.open_issues", return_value=[ISSUE, {**ISSUE, "number": 8}]):
        assert client.post("/api/sandbox/sync", headers=ADMIN).json() == {"open_issues": 2, "queued": 2}
        assert client.post("/api/sandbox/sync", headers=ADMIN).json() == {"open_issues": 2, "queued": 0}
    body = client.get("/api/runs", headers=ADMIN).json()
    assert [run["number"] for run in body["runs"]] == [8, 7] and body["last_synced_at"]


def test_triaged_issue_waits_for_review_without_posting(client, pool):
    with patch("app.services.sandbox.send") as send:
        run = pending_run(client, pool)
    send.assert_not_called()
    assert run["status"] == "done" and run["review_status"] == "pending" and run["posted"] is None
    assert run["result"]["judgment"]["duplicate_of"] == 10
    assert run["result"]["suggestion"]["labels"] == ["bug", "duplicate", "terminal"]


def test_approval_posts_edited_reply_and_labels_once(client, pool):
    run = pending_run(client, pool)
    approval = {"reply": "Thanks! Tracked in #10.", "labels": ["bug", "duplicate"]}
    with patch("app.services.sandbox.add_labels") as add_labels, \
            patch("app.services.sandbox.find_comment", return_value=None), \
            patch("app.services.sandbox.post_comment", return_value="https://github.com/c/1") as post_comment:
        body = client.post(f"/api/runs/{run['run_id']}/approve", headers=ADMIN, json=approval).json()
        assert client.post(f"/api/runs/{run['run_id']}/approve", headers=ADMIN, json=approval).status_code == 409
    add_labels.assert_called_once_with("owner/sandbox", 7, ["bug", "duplicate"], "sandbox-token")
    assert post_comment.call_count == 1
    assert post_comment.call_args.args[2].startswith("Thanks! Tracked in `microsoft/vscode#10`.")
    assert body["posted"]["comment_url"] == "https://github.com/c/1"
    stored = client.get("/api/runs", headers=ADMIN).json()["runs"][0]
    assert stored["review_status"] == "approved" and stored["posted"]["labels"] == ["bug", "duplicate"]


def test_failed_post_returns_run_to_pending(client, pool):
    run = pending_run(client, pool)
    with patch("app.services.sandbox.add_labels"), patch("app.services.sandbox.find_comment", return_value=None), \
            patch("app.services.sandbox.post_comment", side_effect=github.GitHubError("GitHub refused the change")):
        response = client.post(f"/api/runs/{run['run_id']}/approve", headers=ADMIN, json={"reply": "Thanks"})
    assert response.status_code == 502 and response.json()["detail"] == "GitHub refused the change"
    assert client.get("/api/runs", headers=ADMIN).json()["runs"][0]["review_status"] == "pending"


def test_approval_rejects_unknown_labels_and_empty_replies(client, pool):
    run = pending_run(client, pool)
    url = f"/api/runs/{run['run_id']}/approve"
    assert client.post(url, headers=ADMIN, json={"reply": "Thanks", "labels": ["wontfix"]}).status_code == 422
    assert client.post(url, headers=ADMIN, json={"reply": "   "}).status_code == 422


def test_rejection_is_recorded_and_blocks_posting(client, pool):
    run = pending_run(client, pool)
    assert client.post(f"/api/runs/{run['run_id']}/reject", headers=ADMIN).json() == {"review_status": "rejected"}
    with patch("app.services.sandbox.send") as send:
        assert client.post(f"/api/runs/{run['run_id']}/approve", headers=ADMIN, json={"reply": "Hi"}).status_code == 409
    send.assert_not_called()


def test_runs_from_a_previous_sandbox_stay_pending(client, pool):
    run = pending_run(client, pool)
    with patch.object(main, "SANDBOX_REPO", "owner/other"), patch("app.services.sandbox.send") as send:
        assert client.post(f"/api/runs/{run['run_id']}/approve", headers=ADMIN, json={"reply": "Hi"}).status_code == 409
    send.assert_not_called()
    assert client.get("/api/runs", headers=ADMIN).json()["runs"][0]["review_status"] == "pending"


def test_retry_after_a_lost_response_reuses_the_posted_comment(client, pool):
    run = pending_run(client, pool)
    url = f"/api/runs/{run['run_id']}/approve"
    with patch("app.services.sandbox.add_labels"), patch("app.services.sandbox.find_comment", return_value=None), \
            patch("app.services.sandbox.post_comment", side_effect=github.GitHubError("Could not reach GitHub.")):
        assert client.post(url, headers=ADMIN, json={"reply": "Thanks"}).status_code == 502
    marker = sandbox.run_marker(run["run_id"])
    comments = [
        {"user": {"login": "intruder"}, "body": marker, "html_url": "https://github.com/c/8"},
        {"user": {"login": "maintainer"}, "body": "Thanks" + marker, "html_url": "https://github.com/c/9"},
    ]
    responses = [({"login": "maintainer"}, ""), (comments, "")]
    with patch("app.services.sandbox.add_labels"), patch("app.services.github.get", side_effect=responses), \
            patch("app.services.sandbox.post_comment") as post_comment:
        assert client.post(url, headers=ADMIN, json={"reply": "Thanks"}).json()["posted"]["comment_url"].endswith("/9")
    post_comment.assert_not_called()


def test_webhook_refuses_oversized_payloads(client):
    request = signed(opened(body="x" * (main.MAX_WEBHOOK_BYTES + 1)))
    assert client.post("/webhooks/github", **request).status_code == 413


def test_pending_reviews_are_listed_before_reviewed_ones(client, pool):
    run = pending_run(client, pool)
    client.post(f"/api/runs/{run['run_id']}/reject", headers=ADMIN)
    client.post("/webhooks/github", **signed(opened(number=6), delivery="d-2"))
    with pool.connection() as connection:
        connection.execute("update jobs set created_at = now() - interval '1 day' where (input->>'number')::int = 6")
    triage_all(pool)
    assert [item["number"] for item in client.get("/api/runs", headers=ADMIN).json()["runs"]] == [6, 7]


def test_malformed_github_responses_return_the_run_to_pending(client, pool):
    run = pending_run(client, pool)
    with patch("app.services.sandbox.add_labels"), patch("app.services.github.urlopen") as urlopen:
        urlopen.return_value.__enter__.return_value.read.return_value = b"not json"
        response = client.post(f"/api/runs/{run['run_id']}/approve", headers=ADMIN, json={"reply": "Thanks"})
    assert response.status_code == 502
    assert client.get("/api/runs", headers=ADMIN).json()["runs"][0]["review_status"] == "pending"
