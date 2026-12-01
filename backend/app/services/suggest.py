"""Suggest type, priority, labels, and a draft reply for a judged report."""

import json
import re
from pathlib import Path

from app.llm.cache import forget

PROMPT_VERSION = "suggest_v1"
PROMPT = Path(__file__).resolve().parents[1] / "prompts" / f"{PROMPT_VERSION}.txt"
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
SCHEMA = {
    "type": "object",
    "properties": {
        "type": {"type": "string", "enum": list(TYPES)},
        "priority": {"type": "string", "enum": list(PRIORITIES)},
        "labels": {"type": "array", "items": {"type": "string", "enum": list(AREA_LABELS)}},
        "reply": {"type": "string"},
    },
    "required": ["type", "priority", "labels", "reply"],
    "additionalProperties": False,
}
ISSUE_REFERENCE = re.compile(r"#(\d+)")
LINK_PATTERN = re.compile(
    r"https?://|www\.|\]\s*[(\[]|^\s*\[[^\]]+\]:|<!--|</?[a-z][a-z0-9-]*(\s[^<>]*)?/?>"
    r"|<[a-z][\w+.-]*:[^<>\s]*>|[\w.+-]+@[\w-]+(\.[\w-]+)*\.[a-z]{2,}\b",
    re.IGNORECASE | re.MULTILINE,
)


def suggest_triage(report, judgment, candidates, complete):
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
            return finalize(complete(messages, SCHEMA), judgment, known_numbers)
        except ValueError:
            forget(complete, messages, SCHEMA)
    return None


def sparse_report_suggestion():
    return {
        "type": "unclear",
        "priority": "low",
        "labels": ["info-needed"],
        "reply": (
            "Thanks for the report. Could you add more detail? Please describe what you expected, what happened "
            "instead, the steps that trigger it, your VS Code version, and any error messages."
        ),
    }


def finalize(result, judgment, known_numbers):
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

    final_labels = [TYPE_LABELS[kind]]
    if target is not None:
        final_labels.append("duplicate")
    final_labels += [label for label in dict.fromkeys(labels) if label not in final_labels][:MAX_AREA_LABELS]
    return {"type": kind, "priority": priority, "labels": final_labels, "reply": reply.strip()}
