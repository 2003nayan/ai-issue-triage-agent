"""Group a repository's issues by report similarity and summarize the largest groups."""

import json
import time
from pathlib import Path

import numpy as np

from app.llm.cache import forget
from app.llm.groq import RateLimitError
from app.services.judge import sparse_report_judgment
from app.services.suggest import LINK_PATTERN
from scripts.evaluate import issue_text

PROMPT_VERSION = "group_summary_v1"
PROMPT = Path(__file__).resolve().parents[1] / "prompts" / f"{PROMPT_VERSION}.txt"
# Cosine similarity of bge-small report embeddings. Spot checks on 12,000 VS Code issues showed pairs at 0.95+
# were nearly always the same report, while 0.90-0.95 pairs usually shared a specific problem.
GROUP_THRESHOLD = 0.90
NEAR_IDENTICAL = 0.95
TEXT_LIMIT = 2000
MAX_GROUPS_SHOWN = 50
MAX_SUMMARIES = 15
MAX_SUMMARY_WORDS = 30
MAX_RATE_LIMIT_WAIT = 60
MAX_RATE_LIMIT_RETRIES = 3
SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "same_problem": {"type": "array", "items": {"type": "integer"}},
        "low_detail": {"type": "boolean"},
    },
    "required": ["summary", "same_problem", "low_detail"],
    "additionalProperties": False,
}


def group_issues(issues, vectors):
    """Assign each issue to the most similar earlier group leader, or start a new group.

    Leaders are the earliest report in each group, so they are the likely originals. Comparing against
    leaders only, rather than any member, keeps loosely related issues from chaining into one group.
    """
    order = sorted(range(len(issues)), key=lambda index: (issues[index]["created_at"], issues[index]["number"]))
    leaders, members = [], {}
    for index in order:
        if leaders:
            scores = vectors[leaders] @ vectors[index]
            best = int(np.argmax(scores))
            if scores[best] >= GROUP_THRESHOLD:
                members[leaders[best]].append((index, float(scores[best])))
                continue
        leaders.append(index)
        members[index] = []
    groups = []
    for leader in leaders:
        if members[leader]:
            ranked = sorted(members[leader], key=lambda item: -item[1])
            groups.append({
                "canonical": issue_summary(issues[leader]),
                "members": [
                    {**issue_summary(issues[index]), "score": round(score, 3),
                     "tier": "near_identical" if score >= NEAR_IDENTICAL else "similar"}
                    for index, score in ranked
                ],
            })
    groups.sort(key=lambda group: (-len(group["members"]), -group["members"][0]["score"]))
    return groups


def issue_summary(issue):
    return {key: issue[key] for key in ("number", "title", "state")}


def summarize_group(group, reports, complete):
    numbers = [group["canonical"]["number"]] + [member["number"] for member in group["members"][:7]]
    messages = [
        {"role": "system", "content": PROMPT.read_text(encoding="utf-8")},
        {"role": "user", "content": json.dumps({
            "issues": [{"number": number, "report": reports[number][:500]} for number in numbers],
        })},
    ]
    for _ in range(2):
        try:
            result = complete(messages, SCHEMA)
            summary = " ".join(str(result["summary"]).split())
            same = set(result["same_problem"])
            if not summary or len(summary.split()) > MAX_SUMMARY_WORDS or LINK_PATTERN.search(summary):
                raise ValueError("Summary must be a short sentence without links.")
            if not same <= set(numbers):
                raise ValueError("same_problem may only list issues in the group.")
            low_detail = result["low_detail"] is True
            confirmed = sorted(same) if len(same) > 1 and not low_detail else []
            return {"summary": summary, "same_problem": confirmed, "low_detail": low_detail}
        except (KeyError, TypeError, ValueError):
            forget(complete, messages, SCHEMA)
    return None


def analyze(repo, issues, skipped_pull_requests, limited, embedder, complete=None, progress=None):
    """Return counts, groups with similarity scores, and LLM summaries for the largest groups."""
    progress = progress or (lambda *args: None)
    comparable = [issue for issue in issues if sparse_report_judgment(issue_text(issue)) is None]
    texts = [issue_text(issue)[:TEXT_LIMIT] for issue in comparable]
    vectors = embedder.passages(texts, lambda done: progress("embedding", done, len(texts)))
    progress("grouping", 0, len(comparable))
    groups = group_issues(comparable, vectors)
    reports = dict(zip((issue["number"] for issue in comparable), texts, strict=True))

    checked = 0
    if complete is not None:
        to_check = groups[:MAX_SUMMARIES]
        for done, group in enumerate(to_check):
            progress("summarizing", done, len(to_check))
            try:
                group.update(summarize_with_backoff(group, reports, complete) or {})
            except RateLimitError:
                break
            except RuntimeError:
                continue
            checked += "summary" in group

    # Groups of empty templates or spam are real repeats but not useful findings, so list them last.
    groups.sort(key=lambda group: group.get("low_detail", False))
    duplicates = [member for group in groups for member in group["members"]]
    confirmed = sum(max(len(group.get("same_problem", [])) - 1, 0) for group in groups)
    return {
        "repo": repo,
        "analyzed": len(issues),
        "skipped_pull_requests": skipped_pull_requests,
        "limited": limited,
        "too_short": len(issues) - len(comparable),
        "thresholds": {"group": GROUP_THRESHOLD, "near_identical": NEAR_IDENTICAL},
        "groups_count": len(groups),
        "grouped_issues": len(groups) + len(duplicates),
        "possible_duplicates": len(duplicates),
        "near_identical": sum(member["tier"] == "near_identical" for member in duplicates),
        "unique_issues": len(comparable) - len(groups) - len(duplicates),
        "checked_groups": checked,
        "low_detail_groups": sum(group.get("low_detail", False) for group in groups),
        "confirmed_same_problem": confirmed if checked else None,
        "groups": groups[:MAX_GROUPS_SHOWN],
    }


def summarize_with_backoff(group, reports, complete):
    """Wait out a few short Groq rate limits; give up on the remaining summaries after that."""
    for attempt in range(MAX_RATE_LIMIT_RETRIES + 1):
        try:
            return summarize_group(group, reports, complete)
        except RateLimitError as error:
            if attempt == MAX_RATE_LIMIT_RETRIES or error.retry_after > MAX_RATE_LIMIT_WAIT:
                raise
            time.sleep(error.retry_after + 1)
