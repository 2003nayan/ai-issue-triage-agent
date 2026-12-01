"""Issue triage API: queue pasted reports and serve results."""

import os
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, field_validator

from app.db import create_pool, migrate
from app.llm import groq
from app.llm.cache import DatabaseCache
from app.services import analysis, github, suggest
from app.services.search import Embedder, IssueSearch
from app.services.triage import groq_clients, run_triage
from app.worker import JobFailed, Worker, update_progress
from scripts.evaluate import NOISE

FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "dist"
CORPUS_REPO = os.environ.get("TRIAGE_CORPUS_REPO", "microsoft/vscode")
ANALYSIS_LIMIT = int(os.environ.get("TRIAGE_ANALYSIS_LIMIT", "2000"))
ANALYSIS_REUSE = "1 day"


def process_job(app, job):
    api_key = os.environ.get("GROQ_API_KEY")
    if job["kind"] == "demo":
        clients = groq_clients(api_key, app.state.cache) if api_key else None
        return run_triage(job["input"]["report"], app.state.search, clients)
    if job["kind"] == "analysis":
        return run_analysis(app, job, api_key)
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
            raise JobFailed("The newest entries in this repository are all pull requests, so no issues were found to analyze.")
        raise JobFailed("This repository has no issues to analyze.")
    complete = None
    if api_key:
        complete = app.state.cache.wrap(
            partial(groq.complete, api_key, model=suggest.MODEL, name="group_summary"),
            suggest.MODEL,
            analysis.PROMPT_VERSION,
        )
    return analysis.analyze(name, issues, skipped, limited, app.state.search.embedder, complete, report)


@asynccontextmanager
async def lifespan(app):
    url = os.environ["DATABASE_URL"]
    migrate(url)
    app.state.pool = create_pool(url)
    embedder = Embedder(os.environ.get("TRIAGE_MODEL_CACHE"))
    app.state.search = IssueSearch(app.state.pool, embedder, CORPUS_REPO)
    app.state.cache = DatabaseCache(app.state.pool)
    worker = None
    if os.environ.get("TRIAGE_WORKER", "1") != "0":
        worker = Worker(app.state.pool, lambda job: process_job(app, job))
        worker.start()
    yield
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


@app.get("/health")
def health():
    return {"status": "ready"}


@app.post("/api/demo/triage", status_code=202)
def queue_triage(issue: Report, request: Request):
    description = NOISE.sub(" ", issue.description).strip()
    report = f"{issue.title}\n{description}"
    with request.app.state.pool.connection() as connection:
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
              and created_at > now() - %s::interval
            order by created_at desc limit 1
            """,
            (repo, ANALYSIS_REUSE),
        ).fetchone()
        if existing:
            return {"job_id": str(existing["id"]), "status": existing["status"], "repo": repo, "reused": True}
        row = connection.execute(
            "insert into jobs (kind, input) values ('analysis', %s) returning id", (Jsonb({"repo": repo}),)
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


if (FRONTEND / "index.html").is_file():
    app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="frontend")
