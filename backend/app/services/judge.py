"""Build and validate a read-only duplicate judgment."""

import json
import re
from pathlib import Path

from app.llm.cache import forget

PROMPT = Path(__file__).resolve().parents[1] / "prompts" / "judge_v2.txt"
VERDICTS = ("duplicate", "new", "unsure")
RETRY_FEEDBACK = (
    "That judgment was rejected: {error}. Quotes must be copied character for character from one line of each "
    "report, without joining lines or dropping text. Answer again, or use unsure if no exact quotes support a match."
)
SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": list(VERDICTS)},
        "duplicate_of": {"type": ["integer", "null"]},
        "reason": {"type": "string"},
        "issue_quote": {"type": ["string", "null"]},
        "candidate_quote": {"type": ["string", "null"]},
    },
    "required": ["verdict", "duplicate_of", "reason", "issue_quote", "candidate_quote"],
    "additionalProperties": False,
}


def sparse_report_judgment(report):
    title, _, body = report.partition("\n")
    # Short titles without a body rarely provide enough context for a verdict.
    if not re.search(r"\w", body) and len(re.findall(r"\b\w+\b", title)) <= 5:
        return unsure("This report needs more detail. Describe what happened and what triggered it.")
    return None


def judge_issue(issue, candidates, complete):
    report = issue.get("report", "")
    early_judgment = sparse_report_judgment(report)
    if early_judgment is not None:
        return early_judgment
    candidates = list(candidates)[:5]
    if not candidates:
        return unsure("No older matches were found.")

    messages = [
        {"role": "system", "content": PROMPT.read_text(encoding="utf-8")},
        {"role": "user", "content": json.dumps({"issue": issue, "candidates": candidates})},
    ]
    allowed = {candidate["number"]: candidate.get("report", "") for candidate in candidates}
    for _ in range(2):
        result = None
        try:
            result = complete(messages, SCHEMA)
            validate_judgment(result, report, allowed)
            return result
        except ValueError as error:
            forget(complete, messages, SCHEMA)
            if isinstance(result, dict):
                messages = messages + [
                    {"role": "assistant", "content": json.dumps(result)},
                    {"role": "user", "content": RETRY_FEEDBACK.format(error=error)},
                ]
    return unsure("The model did not return a supported judgment. Review the matches manually.")


def unsure(reason):
    return {
        "verdict": "unsure",
        "duplicate_of": None,
        "reason": reason,
        "issue_quote": None,
        "candidate_quote": None,
    }


def validate_judgment(result, issue_report, allowed):
    if not isinstance(result, dict) or result.keys() != SCHEMA["properties"].keys():
        raise ValueError("Unexpected judgment fields")
    verdict = result["verdict"]
    target = result["duplicate_of"]
    reason = result["reason"]
    if verdict not in VERDICTS or not isinstance(reason, str) or not reason.strip():
        raise ValueError("Invalid verdict or reason")
    if len(reason.split()) > 60:
        raise ValueError("Reason exceeds the word limit")
    if verdict == "duplicate":
        if type(target) is not int or target not in allowed:
            raise ValueError("Duplicate target must be a retrieved issue")
        for field, report in (("issue_quote", issue_report), ("candidate_quote", allowed[target])):
            quote = result[field]
            if not isinstance(quote, str) or not quote.strip() or quote not in report:
                raise ValueError("Duplicate judgments require exact evidence from both reports")
    elif any(result[field] is not None for field in ("duplicate_of", "issue_quote", "candidate_quote")):
        raise ValueError("Only duplicate verdicts can include a target or quotes")
