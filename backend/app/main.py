"""Issue triage API: queue reports, serve results, and post approved sandbox replies."""

import hmac
import json
import logging
import os
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from threading import Event, Lock, Thread
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, field_validator

from app.db import create_pool, migrate
from app.llm import groq
from app.llm.cache import DatabaseCache
from app.services import analysis, github, sandbox, suggest
from app.services.search import Embedder, IssueSearch
from app.services.triage import groq_clients, run_triage
from app.worker import JobFailed, Worker, update_progress
from scripts.evaluate import NOISE

FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "dist"
CORPUS_REPO = os.environ.get("TRIAGE_CORPUS_REPO", "microsoft/vscode")
ANALYSIS_LIMIT = int(os.environ.get("TRIAGE_ANALYSIS_LIMIT", "2000"))
ANALYSIS_REUSE = "1 day"
# Public-demo quotas: (new jobs per visitor per hour, new jobs per day for everyone). The daily cap keeps
# a busy day inside Groq's free tier even if a visitor spoofs X-Forwarded-For to dodge the hourly cap.
QUOTAS = {
    "demo": (int(os.environ.get("TRIAGE_DEMO_HOURLY", "20")), int(os.environ.get("TRIAGE_DEMO_DAILY", "300"))),
    "analysis": (
        int(os.environ.get("TRIAGE_ANALYSIS_HOURLY", "3")), int(os.environ.get("TRIAGE_ANALYSIS_DAILY", "10"))
    ),
}
SANDBOX_REPO = os.environ.get("TRIAGE_SANDBOX_REPO")
if SANDBOX_REPO and SANDBOX_REPO.lower() == CORPUS_REPO.lower():
    raise RuntimeError("TRIAGE_SANDBOX_REPO must not be the read-only corpus repository.")
SYNC_MINUTES = float(os.environ.get("TRIAGE_SYNC_MINUTES", "5"))
# GitHub caps webhook payloads at 25 MB; issue events are far smaller.
MAX_WEBHOOK_BYTES = 1_000_000
REVIEW_LABELS = sorted({*suggest.AREA_LABELS, *suggest.TYPE_LABELS.values(), "duplicate"})
log = logging.getLogger(__name__)


def process_job(app, job):
    api_key = os.environ.get("GROQ_API_KEY")
    if job["kind"] == "demo":
        clients = groq_clients(api_key, app.state.cache) if api_key else None
        return run_triage(job["input"]["report"], app.state.search, clients)
    if job["kind"] == "analysis":
        return run_analysis(app, job, api_key)
    if job["kind"] == "sandbox":
        clients = groq_clients(api_key, app.state.cache) if api_key else None
        return run_triage(job["input"]["report"], app.state.search, clients)
    raise ValueError(f"Unknown job kind {job['kind']}")


def run_analysis(app, job, api_key):
    def report(stage, done, total=None):
        update_progress(app.state.pool, job, {"stage": stage, "done": done, "total": total})

    token = os.environ.get("GITHUB_TOKEN")
    report("fetching", 0)
    try:
        name = github.fetch_repo(job["input"]["repo"], token)["full_name"]
        issues, skipped, limited = github.fetch_issues(name, ANALYSIS_LIMIT, token, lambda count: report("fetching", count))
    except github.GitHubError as error:
        raise JobFailed(str(error)) from error
    if not issues:
        if limited:
            raise JobFailed("The download stopped before any open issues were found.")
        raise JobFailed("This repository has no open issues to analyze.")
    complete = None
    if api_key:
        complete = app.state.cache.wrap(
            partial(groq.complete, api_key, model=suggest.MODEL, name="group_summary"),
            suggest.MODEL,
            analysis.PROMPT_VERSION,
        )
    return analysis.analyze(name, issues, skipped, limited, app.state.search.embedder, complete, report)


def issue_report(title, body):
    description = NOISE.sub(" ", body or "").strip()
    return f"{' '.join(NOISE.sub(' ', title).split())}\n{description}"


def queue_sandbox_issue(connection, repo, issue):
    """Store a sandbox issue and queue its triage once. Returns whether a new job was queued."""
    repo_id = connection.execute(
        "insert into repos (full_name) values (%s) on conflict (full_name) do update set full_name = excluded.full_name "
        "returning id",
        (repo,),
    ).fetchone()["id"]
    report = issue_report(issue["title"], issue.get("body"))
    issue_id = connection.execute(
        """
        insert into issues (repo_id, number, title, report, state, created_at) values (%s, %s, %s, %s, %s, %s)
        on conflict (repo_id, number) do update set title = excluded.title, report = excluded.report,
          state = excluded.state
        returning id
        """,
        (repo_id, issue["number"], issue["title"], report, issue.get("state"), issue.get("created_at")),
    ).fetchone()["id"]
    job = connection.execute(
        """
        insert into jobs (kind, issue_id, input) values ('sandbox', %s, %s)
        on conflict (issue_id) where kind = 'sandbox' do nothing returning id
        """,
        (issue_id, Jsonb({"repo": repo, "number": issue["number"], "title": issue["title"], "report": report})),
    ).fetchone()
    return job is not None


def sync_sandbox(pool):
    """Queue open sandbox issues that were missed, for example while the server was asleep."""
    issues = sandbox.open_issues(SANDBOX_REPO, os.environ.get("SANDBOX_GITHUB_TOKEN"))
    with pool.connection() as connection:
        queued = sum(queue_sandbox_issue(connection, SANDBOX_REPO, issue) for issue in issues)
        connection.execute("update repos set last_synced_at = now() where full_name = %s", (SANDBOX_REPO,))
    return {"open_issues": len(issues), "queued": queued}


class SandboxSync:
    def __init__(self, pool):
        self.pool = pool
        self.stopping = Event()
        self.thread = Thread(target=self.loop, name="sandbox-sync", daemon=True)

    def loop(self):
        while not self.stopping.is_set():
            try:
                sync_sandbox(self.pool)
            except Exception:
                log.exception("Sandbox sync failed")
            self.stopping.wait(SYNC_MINUTES * 60)


@asynccontextmanager
async def lifespan(app):
    url = os.environ["DATABASE_URL"]
    migrate(url)
    app.state.pool = create_pool(url)
    with app.state.pool.connection() as connection:
        # A restart mid-approval leaves the run approved but unposted; let the maintainer approve it again.
        connection.execute(
            """
            update triage_runs set review_status = 'pending', reviewed_at = null
            where review_status = 'approved' and posted is null and reviewed_at < now() - interval '2 minutes'
            """
        )
    embedder = Embedder(os.environ.get("TRIAGE_MODEL_CACHE"))
    app.state.search = IssueSearch(app.state.pool, embedder, CORPUS_REPO)
    app.state.cache = DatabaseCache(app.state.pool)
    worker = None
    if os.environ.get("TRIAGE_WORKER", "1") != "0":
        worker = Worker(app.state.pool, lambda job: process_job(app, job))
        worker.start()
    syncer = None
    if worker and SANDBOX_REPO and os.environ.get("SANDBOX_GITHUB_TOKEN"):
        syncer = SandboxSync(app.state.pool)
        syncer.thread.start()
    yield
    if syncer:
        syncer.stopping.set()
    if worker:
        worker.stop()
    app.state.pool.close()


app = FastAPI(title="Issue Triage", lifespan=lifespan)


class Report(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    description: str = Field(default="", max_length=6000)

    @field_validator("title")
    @classmethod
    def clean_title(cls, value):
        cleaned = NOISE.sub(" ", value)
        title = " ".join(cleaned.split())
        if not title:
            raise ValueError("Enter an issue title.")
        return title


class VisitorLimiter:
    def __init__(self):
        self.recent = defaultdict(deque)
        self.lock = Lock()

    def allow(self, key, limit, window=3600):
        now = time.monotonic()
        with self.lock:
            stamps = self.recent[key]
            while stamps and stamps[0] <= now - window:
                stamps.popleft()
            if not stamps:
                del self.recent[key]
            if len(stamps) >= limit:
                return False
            self.recent[key].append(now)
            return True


visitors = VisitorLimiter()


def client_ip(request):
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def check_quota(connection, request, kind):
    hourly, daily = QUOTAS[kind]
    # Held until the caller's insert commits, so overlapping requests cannot both take the last slot.
    connection.execute("select pg_advisory_xact_lock(hashtext(%s))", (f"quota:{kind}",))
    today = connection.execute(
        "select count(*) as n from jobs where kind = %s and created_at > now() - interval '1 day'", (kind,)
    ).fetchone()["n"]
    if today >= daily:
        raise HTTPException(status_code=429, detail="The demo has reached today's limit. Please try again tomorrow.")
    if not visitors.allow((kind, client_ip(request)), hourly):
        raise HTTPException(status_code=429, detail="You've reached the hourly limit. Please try again later.")


@app.get("/health")
def health():
    return {"status": "ready"}


@app.post("/api/demo/triage", status_code=202)
def queue_triage(issue: Report, request: Request):
    description = NOISE.sub(" ", issue.description).strip()
    report = f"{issue.title}\n{description}"
    with request.app.state.pool.connection() as connection:
        check_quota(connection, request, "demo")
        row = connection.execute(
            "insert into jobs (kind, input) values ('demo', %s) returning id", (Jsonb({"report": report}),)
        ).fetchone()
    return {"job_id": str(row["id"]), "status": "queued"}


def load_job(pool, job_id, kind):
    with pool.connection() as connection:
        job = connection.execute(
            """
            select j.status, j.created_at, j.progress, r.result from jobs j
            left join triage_runs r on r.job_id = j.id
            where j.id = %s and j.kind = %s
            """,
            (job_id, kind),
        ).fetchone()
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        ahead = 0
        if job["status"] == "queued":
            ahead = connection.execute(
                "select count(*) as n from jobs where status in ('queued', 'running') and created_at < %s",
                (job["created_at"],),
            ).fetchone()["n"]
    return job, ahead


@app.get("/api/demo/jobs/{job_id}")
def job_status(job_id: UUID, request: Request):
    job, ahead = load_job(request.app.state.pool, job_id, "demo")
    return {"status": job["status"], "queued_ahead": ahead, "result": job["result"]}


class AnalysisRequest(BaseModel):
    repo_url: str = Field(min_length=1, max_length=300)


@app.post("/api/analyses", status_code=202)
def queue_analysis(body: AnalysisRequest, request: Request):
    try:
        repo = github.parse_repo(body.repo_url)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    with request.app.state.pool.connection() as connection:
        existing = connection.execute(
            """
            select id, status from jobs
            where kind = 'analysis' and lower(input->>'repo') = lower(%s) and status <> 'failed'
              and input->>'issue_state' = 'open'
              and created_at > now() - %s::interval
            order by created_at desc limit 1
            """,
            (repo, ANALYSIS_REUSE),
        ).fetchone()
        if existing:
            return {"job_id": str(existing["id"]), "status": existing["status"], "repo": repo, "reused": True}
        check_quota(connection, request, "analysis")
        row = connection.execute(
            "insert into jobs (kind, input) values ('analysis', %s) returning id",
            (Jsonb({"repo": repo, "issue_state": "open"}),),
        ).fetchone()
    return {"job_id": str(row["id"]), "status": "queued", "repo": repo, "reused": False}


@app.get("/api/analyses/{job_id}")
def analysis_status(job_id: UUID, request: Request):
    job, ahead = load_job(request.app.state.pool, job_id, "analysis")
    progress = job["progress"] or {}
    error = None
    if job["status"] == "failed":
        error = progress.get("error") or "The analysis failed. Try again later."
    return {
        "status": job["status"],
        "queued_ahead": ahead,
        "progress": {key: progress.get(key) for key in ("stage", "done", "total")} if progress.get("stage") else None,
        "error": error,
        "result": job["result"],
    }


def require_admin(request: Request):
    token = os.environ.get("TRIAGE_ADMIN_TOKEN")
    if not token or not SANDBOX_REPO:
        raise HTTPException(status_code=503, detail="Set TRIAGE_ADMIN_TOKEN and TRIAGE_SANDBOX_REPO to use the review queue.")
    supplied = request.headers.get("Authorization", "")
    if not hmac.compare_digest(supplied.encode(), f"Bearer {token}".encode()):
        raise HTTPException(status_code=401, detail="Enter the admin token.")


def record_delivery_and_queue(pool, delivery, event, payload):
    with pool.connection() as connection:
        fresh = connection.execute(
            "insert into webhook_deliveries (delivery_id) values (%s) on conflict do nothing returning delivery_id",
            (delivery,),
        ).fetchone()
        if fresh is None:
            return "duplicate"
        issue = payload.get("issue") or {}
        repo = (payload.get("repository") or {}).get("full_name", "")
        if (
            event != "issues" or payload.get("action") not in ("opened", "reopened")
            or not SANDBOX_REPO or repo.lower() != SANDBOX_REPO.lower() or "pull_request" in issue
        ):
            return "ignored"
        return "queued" if queue_sandbox_issue(connection, SANDBOX_REPO, issue) else "already queued"


@app.post("/webhooks/github", status_code=202)
async def github_webhook(request: Request):
    if int(request.headers.get("Content-Length") or 0) > MAX_WEBHOOK_BYTES:
        raise HTTPException(status_code=413, detail="Payload too large")
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_WEBHOOK_BYTES:
            raise HTTPException(status_code=413, detail="Payload too large")
    secret = os.environ.get("GITHUB_WEBHOOK_SECRET")
    if not sandbox.verify_signature(secret, body, request.headers.get("X-Hub-Signature-256")):
        raise HTTPException(status_code=401, detail="Invalid signature")
    delivery = request.headers.get("X-GitHub-Delivery")
    if not delivery:
        raise HTTPException(status_code=400, detail="Missing delivery ID")
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid JSON") from None
    event = request.headers.get("X-GitHub-Event", "")
    status = await run_in_threadpool(record_delivery_and_queue, request.app.state.pool, delivery, event, payload)
    return {"status": status}


@app.post("/api/sandbox/sync", dependencies=[Depends(require_admin)])
def sync_now(request: Request):
    try:
        return sync_sandbox(request.app.state.pool)
    except (github.GitHubError, RuntimeError) as error:
        raise HTTPException(status_code=502, detail=str(error)) from None


@app.get("/api/runs", dependencies=[Depends(require_admin)])
def list_runs(request: Request):
    with request.app.state.pool.connection() as connection:
        rows = connection.execute(
            """
            select j.id as job_id, j.status, j.input->>'repo' as repo, (j.input->>'number')::int as number,
              j.input->>'title' as title, j.created_at, r.id as run_id, r.result, r.review_status, r.reviewed_at,
              r.posted
            from jobs j left join triage_runs r on r.job_id = j.id
            where j.kind = 'sandbox'
            order by (j.status <> 'done' or r.review_status = 'pending') desc, j.created_at desc,
              (j.input->>'number')::int desc
            limit 100
            """
        ).fetchall()
        synced = connection.execute(
            "select last_synced_at from repos where full_name = %s", (SANDBOX_REPO,)
        ).fetchone()
    return {
        "repo": SANDBOX_REPO,
        "corpus_repo": CORPUS_REPO,
        "allowed_labels": REVIEW_LABELS,
        "last_synced_at": synced["last_synced_at"] if synced else None,
        "runs": [{**row, "job_id": str(row["job_id"]), "run_id": row["run_id"] and str(row["run_id"])} for row in rows],
    }


class Approval(BaseModel):
    reply: str = Field(min_length=1, max_length=3000)
    labels: list[str] = Field(default_factory=list, max_length=8)

    @field_validator("reply")
    @classmethod
    def require_text(cls, value):
        if not value.strip():
            raise ValueError("Write a reply before posting.")
        return value

    @field_validator("labels")
    @classmethod
    def known_labels(cls, value):
        unknown = sorted(set(value) - set(REVIEW_LABELS))
        if unknown:
            raise ValueError(f"Unknown labels: {', '.join(unknown)}")
        return list(dict.fromkeys(value))


def review_target(connection, run_id):
    run = connection.execute(
        """
        update triage_runs r set review_status = 'approved', reviewed_at = now()
        from jobs j
        where r.id = %s and r.job_id = j.id and j.kind = 'sandbox' and r.review_status = 'pending'
          and lower(j.input->>'repo') = lower(%s)
        returning j.input->>'repo' as repo, (j.input->>'number')::int as number
        """,
        (run_id, SANDBOX_REPO),
    ).fetchone()
    if run is None:
        raise HTTPException(
            status_code=409, detail="This run was already reviewed, belongs to another repository, or does not exist."
        )
    return run


@app.post("/api/runs/{run_id}/approve", dependencies=[Depends(require_admin)])
def approve_run(run_id: UUID, approval: Approval, request: Request):
    pool = request.app.state.pool
    # Claim the run first so a double click cannot post twice.
    with pool.connection() as connection:
        run = review_target(connection, run_id)
    token = os.environ.get("SANDBOX_GITHUB_TOKEN")
    try:
        if not token:
            raise github.GitHubError("Set SANDBOX_GITHUB_TOKEN to post to GitHub.")
        # Labels first: re-adding them on a retry is harmless, a second comment is not.
        sandbox.add_labels(run["repo"], run["number"], approval.labels, token)
        url = sandbox.find_comment(run["repo"], run["number"], run_id, token) or sandbox.post_comment(
            run["repo"], run["number"], sandbox.comment_body(approval.reply, CORPUS_REPO, run_id), token
        )
    except (github.GitHubError, RuntimeError) as error:
        with pool.connection() as connection:
            connection.execute(
                "update triage_runs set review_status = 'pending', reviewed_at = null where id = %s", (run_id,)
            )
        raise HTTPException(status_code=502, detail=str(error)) from None
    posted = {"reply": approval.reply, "labels": approval.labels, "comment_url": url}
    with pool.connection() as connection:
        connection.execute("update triage_runs set posted = %s where id = %s", (Jsonb(posted), run_id))
    return {"review_status": "approved", "posted": posted}


@app.post("/api/runs/{run_id}/reject", dependencies=[Depends(require_admin)])
def reject_run(run_id: UUID, request: Request):
    with request.app.state.pool.connection() as connection:
        rejected = connection.execute(
            """
            update triage_runs r set review_status = 'rejected', reviewed_at = now() from jobs j
            where r.id = %s and r.job_id = j.id and j.kind = 'sandbox' and r.review_status = 'pending'
            returning r.id
            """,
            (run_id,),
        ).fetchone()
    if rejected is None:
        raise HTTPException(status_code=409, detail="This run was already reviewed or does not exist.")
    return {"review_status": "rejected"}


if (FRONTEND / "index.html").is_file():
    app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="frontend")
