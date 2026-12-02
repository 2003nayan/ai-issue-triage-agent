"""Run the full triage pipeline for one report."""

from functools import partial

from app.llm import groq
from app.services import suggest
from app.services.injection import remove_instructions
from app.services.judge import PROMPT as JUDGE_PROMPT
from app.services.judge import judge_issue, sparse_report_judgment, unsure

REPORT_LIMIT = 1800


def groq_clients(api_key, cache):
    return (
        cache.wrap(partial(groq.complete, api_key), groq.MODEL, JUDGE_PROMPT.stem),
        cache.wrap(
            partial(groq.complete, api_key, model=suggest.MODEL, name="triage_suggestion"),
            suggest.MODEL,
            suggest.PROMPT_VERSION,
        ),
    )


def run_triage(report, search, clients=None):
    """Return matches, a judgment, and suggestions. Rate limits propagate so the job can be retried."""
    result = sparse_report_judgment(report)
    if result is not None:
        return {
            "matches": [],
            "judgment": result,
            "judge_available": True,
            "suggestion": suggest.sparse_report_suggestion(),
        }

    candidates = search.search(report)
    matches = [{"number": item["number"], "title": item["title"]} for item in candidates]
    unavailable = {
        "matches": matches,
        "judgment": unsure("The AI judge is unavailable. You can still review the similar issues."),
        "judge_available": False,
        "suggestion": None,
    }
    if clients is None:
        return unavailable
    judge_complete, suggest_complete = clients
    try:
        judgment = judge_issue(
            {"report": report[:REPORT_LIMIT]},
            [{"number": item["number"], "report": item["report"]} for item in candidates],
            judge_complete,
        )
    except groq.RateLimitError:
        raise
    except RuntimeError:
        return unavailable
    cleaned, ignored = remove_instructions(report[:REPORT_LIMIT])
    try:
        suggestion = suggest.suggest_triage(cleaned, judgment, matches, suggest_complete, report[:REPORT_LIMIT])
    except groq.RateLimitError:
        raise
    except RuntimeError:
        suggestion = None
    if suggestion is not None:
        suggestion["ignored_instructions"] = ignored
    return {"matches": matches, "judgment": judgment, "judge_available": True, "suggestion": suggestion}
