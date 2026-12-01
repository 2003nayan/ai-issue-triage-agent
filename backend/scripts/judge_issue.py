"""Judge an issue from a local snapshot using its five best older matches."""

import argparse
import json
import os
from functools import partial
from pathlib import Path

from app.llm.groq import complete
from app.services.judge import judge_issue, sparse_report_judgment

from .evaluate import KeywordSearch, issue_text


def evidence(issue):
    return {"number": issue["number"], "report": issue_text(issue)[:1800]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--issue", required=True, type=int)
    parser.add_argument("--search", choices=("keyword", "semantic"), default="semantic")
    parser.add_argument("--cache-dir", type=Path)
    args = parser.parse_args()
    with args.snapshot.open(encoding="utf-8") as source:
        issues = {item["number"]: item for item in json.load(source)["issues"]}
    if args.issue not in issues:
        parser.error(f"Issue #{args.issue} is missing from the snapshot.")
    query = evidence(issues[args.issue])
    early_judgment = sparse_report_judgment(query["report"])
    if early_judgment is not None:
        print(json.dumps({"issue": args.issue, "candidates": [], **early_judgment}, indent=2))
        return
    key = os.environ.get("GROQ_API_KEY")
    if not key:
        parser.error("Set GROQ_API_KEY before requesting a judgment.")
    if args.search == "semantic":
        from .semantic_search import SemanticSearch

        search = SemanticSearch(issues, [args.issue], args.cache_dir)
    else:
        search = KeywordSearch(issues.values())
    numbers = search.search(args.issue, limit=5)
    try:
        judgment = judge_issue(
            query,
            [evidence(issues[number]) for number in numbers],
            partial(complete, key),
        )
    except RuntimeError as error:
        parser.exit(1, f"{error} Search matches: {numbers}\n")
    print(json.dumps({"issue": args.issue, "candidates": numbers, **judgment}, indent=2))


if __name__ == "__main__":
    main()
