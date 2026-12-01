"""Prepare and judge the latest 20% of duplicate pairs in an issue snapshot."""

import argparse
import json
import os
import time
from functools import partial
from pathlib import Path

from app.llm.groq import RateLimitError, complete
from app.services.judge import judge_issue

from .evaluate import chronological_pairs
from .judge_issue import evidence


def prepare(snapshot, cache_dir):
    from .semantic_search import SemanticSearch

    issues = {item["number"]: item for item in snapshot["issues"]}
    pairs = chronological_pairs(snapshot["pairs"], issues)
    if not pairs:
        raise ValueError("The snapshot contains no duplicate pairs.")
    held_out = pairs[len(pairs) * 4 // 5:]
    search = SemanticSearch(issues, [pair["duplicate"] for pair in held_out], cache_dir)
    cases = []
    for pair in held_out:
        query = pair["duplicate"]
        matches = search.search(query, limit=5)
        cases.append({
            "query": evidence(issues[query]),
            "candidates": [evidence(issues[number]) for number in matches],
            "original": pair["original"],
        })
    return cases


def score(cases, results):
    retrieved = correct = wrong_duplicate = unsure = new = 0
    for case, result in zip(cases, results, strict=True):
        original = case["original"]
        retrieved += any(candidate["number"] == original for candidate in case["candidates"])
        if result["verdict"] == "duplicate":
            correct += result["duplicate_of"] == original
            wrong_duplicate += result["duplicate_of"] != original
        else:
            unsure += result["verdict"] == "unsure"
            new += result["verdict"] == "new"
    return {
        "cases": len(cases),
        "original_in_top_five": retrieved,
        "correct_original": correct,
        "wrong_duplicate": wrong_duplicate,
        "unsure": unsure,
        "new": new,
    }


def read_json(path):
    with path.open(encoding="utf-8") as source:
        return json.load(source)


def complete_with_retry(key, messages, schema):
    for attempt in range(3):
        try:
            return complete(key, messages, schema)
        except RateLimitError as error:
            if attempt == 2 or error.retry_after > 120:
                raise
            delay = max(error.retry_after, 1)
            print(f"Groq rate limit reached. Retrying in {delay}s.", flush=True)
            time.sleep(delay)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    prep = subcommands.add_parser("prepare", help="Retrieve matches locally and save the test cases")
    prep.add_argument("snapshot", type=Path)
    prep.add_argument("cases", type=Path)
    prep.add_argument("--cache-dir", type=Path)
    run = subcommands.add_parser("run", help="Send prepared cases to Groq and score the judgments")
    run.add_argument("cases", type=Path)
    run.add_argument("results", type=Path)
    run.add_argument("--interval", type=int, default=20, help="Seconds between judgments")
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            cases = prepare(read_json(args.snapshot), args.cache_dir)
            with args.cases.open("x", encoding="utf-8") as output:
                json.dump(cases, output, indent=2)
            print(f"Prepared {len(cases)} held-out cases.")
            return

        key = os.environ.get("GROQ_API_KEY")
        if not key:
            parser.error("Set GROQ_API_KEY before requesting judgments.")
        if args.interval < 0:
            parser.error("--interval must be nonnegative.")
        cases = read_json(args.cases)
        complete_with_key = partial(complete_with_retry, key)
        results = []
        with args.results.open("x", encoding="utf-8") as output:
            for index, case in enumerate(cases):
                if index:
                    time.sleep(args.interval)
                result = judge_issue(case["query"], case["candidates"], complete_with_key)
                results.append(result)
                record = {"issue": case["query"]["number"], "original": case["original"], **result}
                print(json.dumps(record), file=output, flush=True)
                print(f"Judged {index + 1}/{len(cases)}", flush=True)
        print(json.dumps(score(cases, results), indent=2))
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
