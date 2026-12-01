"""Local paste-an-issue demo API."""

import os
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from app.llm.cache import ResponseCache
from app.llm.groq import MODEL as JUDGE_MODEL
from app.llm.groq import complete
from app.services import suggest
from app.services.demo_search import DemoSearch
from app.services.judge import PROMPT as JUDGE_PROMPT
from app.services.judge import judge_issue, sparse_report_judgment, unsure
from scripts.evaluate import NOISE

DEFAULT_INDEX = Path(__file__).resolve().parents[1] / "data" / "vscode-index.npz"
FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "dist"


@asynccontextmanager
async def lifespan(app):
    index = Path(os.environ.get("TRIAGE_INDEX_PATH", DEFAULT_INDEX))
    app.state.search = DemoSearch(index, os.environ.get("TRIAGE_MODEL_CACHE"))
    app.state.cache = ResponseCache()
    yield


app = FastAPI(title="Issue Triage Demo", lifespan=lifespan)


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


@app.post("/api/demo/triage")
def triage(issue: Report, request: Request):
    description = NOISE.sub(" ", issue.description).strip()
    report = f"{issue.title}\n{description}"
    result = sparse_report_judgment(report)
    if result is not None:
        return {
            "matches": [],
            "judgment": result,
            "judge_available": True,
            "suggestion": suggest.sparse_report_suggestion(),
        }

    candidates = request.app.state.search.search(report)
    matches = [{"number": item["number"], "title": item["title"]} for item in candidates]
    api_key = os.environ.get("GROQ_API_KEY")
    if api_key:
        cache = request.app.state.cache
        try:
            result = judge_issue(
                {"report": report[:1800]},
                [{"number": item["number"], "report": item["report"]} for item in candidates],
                cache.wrap(partial(complete, api_key), JUDGE_MODEL, JUDGE_PROMPT.stem),
            )
        except RuntimeError:
            result = None
        if result is not None:
            try:
                suggestion = suggest.suggest_triage(
                    report[:1800],
                    result,
                    matches,
                    cache.wrap(
                        partial(complete, api_key, model=suggest.MODEL, name="triage_suggestion"),
                        suggest.MODEL,
                        suggest.PROMPT_VERSION,
                    ),
                )
            except RuntimeError:
                suggestion = None
            return {"matches": matches, "judgment": result, "judge_available": True, "suggestion": suggestion}
    return {
        "matches": matches,
        "judgment": unsure("The AI judge is unavailable. You can still review the similar issues."),
        "judge_available": False,
        "suggestion": None,
    }


if (FRONTEND / "index.html").is_file():
    app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="frontend")
