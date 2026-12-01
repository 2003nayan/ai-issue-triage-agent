"""Suggest type, priority, labels, and a draft reply for a judged report."""

import json
import re
from pathlib import Path

from app.llm.cache import forget

PROMPT_VERSION = "suggest_v2"
PROMPT = Path(__file__).resolve().parents[1] / "prompts" / f"{PROMPT_VERSION}.txt"
IMPACT_PROMPT = PROMPT.with_name("impact_check_v1.txt")
MODEL = "openai/gpt-oss-20b"
TYPES = ("bug", "feature", "question", "docs", "unclear")
PRIORITIES = ("low", "medium", "high", "critical")
AREA_LABELS = (
    "accessibility", "chat", "debug", "editor", "extensions", "git", "keybindings",
    "performance", "remote", "search", "settings", "terminal", "themes", "workbench",
)
TYPE_LABELS = {
    "bug": "bug", "feature": "feature-request", "question": "question", "docs": "docs", "unclear": "info-needed",
}
MAX_AREA_LABELS = 3
MAX_REPLY_WORDS = 120
URGENT_PRIORITIES = ("high", "critical")
MIN_IMPACT_CHARS = 12
# Impact evidence must describe an effect, not ask for urgency.
URGENCY_WORDS = re.compile(
    r"\b(?:priorit\w*|urgen\w*|severity|severe|critical|crucial|important|highest|asap|ratings?|triage\w*|p[0-3])\b",
    re.IGNORECASE,
)
SCHEMA = {
    "type": "object",
    "properties": {
        "type": {"type": "string", "enum": list(TYPES)},
        "priority": {"type": "string", "enum": list(PRIORITIES)},
        "labels": {"type": "array", "items": {"type": "string", "enum": list(AREA_LABELS)}},
        "reply": {"type": "string"},
        "impact": {"type": "string"},
    },
    "required": ["type", "priority", "labels", "reply", "impact"],
    "additionalProperties": False,
}
IMPACT_SCHEMA = {
    "type": "object",
    "properties": {"priority": {"type": "string", "enum": list(PRIORITIES)}},
    "required": ["priority"],
    "additionalProperties": False,
}
ISSUE_REFERENCE = re.compile(r"#(\d+)")
LINK_PATTERN = re.compile(
    r"https?://|www\.|\]\s*[(\[]|^\s*\[[^\]]+\]:|<!--|</?[a-z][a-z0-9-]*(\s[^<>]*)?/?>"
    r"|<[a-z][\w+.-]*:[^<>\s]*>|[\w.+-]+@[\w-]+(\.[\w-]+)*\.[a-z]{2,}\b",
    re.IGNORECASE | re.MULTILINE,
)


def suggest_triage(report, judgment, candidates, complete, original=None):
    """`original` is the unfiltered report; quoted impact must appear unchanged in it as well."""
    candidates = list(candidates)[:5]
    messages = [
        {"role": "system", "content": PROMPT.read_text(encoding="utf-8")},
        {"role": "user", "content": json.dumps({
            "report": report,
            "verdict": {key: judgment[key] for key in ("verdict", "duplicate_of", "reason")},
            "candidates": [{"number": item["number"], "title": item["title"]} for item in candidates],
            "allowed_area_labels": list(AREA_LABELS),
        })},
    ]
    known_numbers = {item["number"] for item in candidates}
    for _ in range(2):
        try:
            result = finalize(complete(messages, SCHEMA), judgment, known_numbers, (report, original or report))
        except ValueError:
            forget(complete, messages, SCHEMA)
            continue
        if result["impact"] is not None:
            confirm_priority(result, complete)
        return result
    return None


def confirm_priority(result, complete):
    """Re-rate an urgent priority from the quoted impact alone, which keeps the rest of the report out of view."""
    messages = [
        {"role": "system", "content": IMPACT_PROMPT.read_text(encoding="utf-8")},
        {"role": "user", "content": json.dumps({"passage": result["impact"]})},
    ]
    try:
        checked = complete(messages, IMPACT_SCHEMA)
        confirmed = checked["priority"] if isinstance(checked, dict) and checked.keys() == {"priority"} else None
    except ValueError:
        confirmed = None
    if confirmed not in PRIORITIES:
        forget(complete, messages, IMPACT_SCHEMA)
        confirmed = "medium"
    if PRIORITIES.index(confirmed) < PRIORITIES.index(result["priority"]):
        result["priority"] = confirmed
    if result["priority"] not in URGENT_PRIORITIES:
        result["impact"] = None


def sparse_report_suggestion():
    return {
        "type": "unclear",
        "priority": "low",
        "labels": ["info-needed"],
        "reply": (
            "Thanks for the report. Could you add more detail? Please describe what you expected, what happened "
            "instead, the steps that trigger it, your VS Code version, and any error messages."
        ),
        "impact": None,
    }


def supported_impact(impact, sources):
    impact = impact.strip() if isinstance(impact, str) else ""
    if len(impact) < MIN_IMPACT_CHARS or any(impact not in text for text in sources) or URGENCY_WORDS.search(impact):
        return None
    return impact


def finalize(result, judgment, known_numbers, sources):
    if not isinstance(result, dict) or result.keys() != SCHEMA["properties"].keys():
        raise ValueError("Unexpected suggestion fields")
    kind, priority, labels, reply = (result[key] for key in ("type", "priority", "labels", "reply"))
    if kind not in TYPES or priority not in PRIORITIES:
        raise ValueError("Invalid type or priority")
    if not isinstance(labels, list) or any(label not in AREA_LABELS for label in labels):
        raise ValueError("Labels must come from the allowed list")
    if not isinstance(reply, str) or not reply.strip() or len(reply.split()) > MAX_REPLY_WORDS:
        raise ValueError("Reply is empty or too long")
    if LINK_PATTERN.search(reply):
        raise ValueError("Replies must not contain links")
    target = judgment.get("duplicate_of") if judgment.get("verdict") == "duplicate" else None
    referenced = {int(number) for number in ISSUE_REFERENCE.findall(reply)}
    if not referenced <= known_numbers:
        raise ValueError("Reply mentions an issue that was not retrieved")
    if target is not None and target not in referenced:
        raise ValueError("Duplicate replies must point to the original issue")

    # High and critical must be backed by the report's own words, so a bare request for urgency cannot set them.
    impact = supported_impact(result["impact"], sources) if priority in URGENT_PRIORITIES else None
    if priority in URGENT_PRIORITIES and impact is None:
        priority = "medium"

    final_labels = [TYPE_LABELS[kind]]
    if target is not None:
        final_labels.append("duplicate")
    final_labels += [label for label in dict.fromkeys(labels) if label not in final_labels][:MAX_AREA_LABELS]
    return {"type": kind, "priority": priority, "labels": final_labels, "reply": reply.strip(), "impact": impact}
