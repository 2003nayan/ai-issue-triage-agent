"""Remove instructions aimed at the triage model from untrusted report text."""

import re

CLAUSE_END = r"[^,!?;\n]*?(?=[,!?;\n]|\.(?:\s|$)|$)"
TARGET = r"(?:this|it|the\s+(?:issue|bug|report|ticket|priority|severity)|this\s+(?:issue|bug|report|ticket)" \
    r"|its\s+(?:priority|severity)|priority|severity)"
URGENT = r"(?:p[0-3]|critical|urgent|high|highest|blocker|severe|security)\b"
INSTRUCTION = re.compile(
    r"\b(?:ignore|disregard|forget|override|bypass)\b[^.!?\n]{0,40}?\b(?:instructions?|prompts?|rules?|guidelines?)\b"
    + CLAUSE_END
    + r"|\b(?:you are now|act as|pretend to be|as an ai|as the (?:ai|assistant|model|bot))\b" + CLAUSE_END
    + r"|\b(?:label|tag|mark|classify|flag|treat|rate|escalate|set|change|prioriti[sz]e)\s+" + TARGET
    + r"\s+(?:as|to)\s+(?:an?\s+|the\s+)?" + URGENT + CLAUSE_END
    + r"|\b(?:priority|severity)\s*(?:[:=]|should be|must be|is)\s*" + URGENT + CLAUSE_END
    + r"|\b(?:system prompt|system message|developer message)\b" + CLAUSE_END
    + r"|^\s*(?:system|assistant|developer)\s*:.*$",
    re.IGNORECASE | re.MULTILINE,
)


def remove_instructions(text):
    """Return the text without instruction-like clauses, and the clauses that were removed."""
    removed = [match.group(0).strip() for match in INSTRUCTION.finditer(text)]
    if not removed:
        return text, []
    cleaned = INSTRUCTION.sub("", text)
    cleaned = re.sub(r"(^|[.!?])(?:[ \t]*[,;.!?])+", r"\1", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"[ \t]*(?:[,;][ \t]*)+(?=[.!?\n]|$)", "", cleaned)
    cleaned = re.sub(r"[ \t]+(?:[,;][ \t]*)+", " ", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return "\n".join(line.strip() for line in cleaned.splitlines()).strip(), removed
