"""Issue triage API: queue pasted reports and serve results."""

import os
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, field_validator

from app.db import create_pool, migrate
from app.llm.cache import DatabaseCache
from app.services.search import Embedder, IssueSearch
from app.services.triage import groq_clients, run_triage
from app.worker import Worker
from scripts.evaluate import NOISE

FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "dist"
CORPUS_REPO = os.environ.get("TRIAGE_CORPUS_REPO", "microsoft/vscode")


def process_job(app, job):
    if job["kind"] != "demo":
        raise ValueError(f"Unknown job kind {job['kind']}")
    api_key = os.environ.get("GROQ_API_KEY")
    clients = groq_clients(api_key, app.state.cache) if api_key else None
    return run_triage(job["input"]["report"], app.state.search, clients)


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


@app.get("/api/demo/jobs/{job_id}")
def job_status(job_id: UUID, request: Request):
    with request.app.state.pool.connection() as connection:
        job = connection.execute(
            """
            select j.status, j.created_at, r.result from jobs j
            left join triage_runs r on r.job_id = j.id
            where j.id = %s and j.kind = 'demo'
            """,
            (job_id,),
        ).fetchone()
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        ahead = 0
        if job["status"] == "queued":
            ahead = connection.execute(
                "select count(*) as n from jobs where status in ('queued', 'running') and created_at < %s",
                (job["created_at"],),
            ).fetchone()["n"]
    return {"status": job["status"], "queued_ahead": ahead, "result": job["result"]}


if (FRONTEND / "index.html").is_file():
    app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="frontend")
