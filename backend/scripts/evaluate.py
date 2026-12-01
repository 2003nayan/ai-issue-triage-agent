"""Search a local issue snapshot and compare retrieval methods."""

import argparse
import json
import math
import re
from collections import Counter
from pathlib import Path

NOISE = re.compile(
    r"<!--.*?(?:-->|$)|```.*?(?:```|$)|https?://[^\s<>)]+|(?:[\w.-]+/[\w.-]+)?#\d+",
    re.DOTALL,
)


def issue_text(issue):
    text = f'{issue["title"]}\n{issue["body"] or ""}'
    return NOISE.sub(" ", text)[:8000]


def issue_terms(issue):
    return Counter(re.findall(r"[^\W_]+", issue_text(issue).casefold()))


class KeywordSearch:
    def __init__(self, issues):
        self.issues = {issue["number"]: issue for issue in issues}
        self.terms = {number: issue_terms(issue) for number, issue in self.issues.items()}
        self.norms = {
            number: math.sqrt(sum(value ** 2 for value in terms.values()))
            for number, terms in self.terms.items()
        }

    def search(self, number, limit=10):
        query = self.issues[number]
        query_terms = self.terms[number]
        if not query_terms:
            return []
        scores = []
        for candidate, terms in self.terms.items():
            if self.issues[candidate]["created_at"] >= query["created_at"]:
                continue
            overlap = sum(count * terms[term] for term, count in query_terms.items())
            if overlap:
                score = overlap / (self.norms[number] * self.norms[candidate])
                scores.append((-score, candidate))
        return [candidate for _, candidate in sorted(scores)[:limit]]


def evaluate(search, pairs):
    hits_at_five = hits_at_ten = 0
    reciprocal_rank = 0.0
    for pair in pairs:
        results = search.search(pair["duplicate"])
        if pair["original"] in results:
            rank = results.index(pair["original"]) + 1
            hits_at_five += rank <= 5
            hits_at_ten += 1
            reciprocal_rank += 1 / rank
    count = len(pairs)
    return {
        "queries": count,
        "recall_at_5": hits_at_five / count if count else None,
        "recall_at_10": hits_at_ten / count if count else None,
        "mrr_at_10": reciprocal_rank / count if count else None,
    }


def evaluate_splits(search, pairs, cutoff):
    return {"dev": evaluate(search, pairs[:cutoff]), "test": evaluate(search, pairs[cutoff:])}


def chronological_pairs(pairs, issues):
    return sorted(
        pairs,
        key=lambda pair: (issues[pair["duplicate"]]["created_at"], pair["duplicate"]),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--issue", type=int, help="Show the five best matches for this issue")
    parser.add_argument("--compare", action="store_true", help="Compare keyword and embedding search")
    parser.add_argument("--cache-dir", type=Path, help="FastEmbed model cache directory")
    args = parser.parse_args()
    if args.compare and args.issue is not None:
        parser.error("--compare and --issue are mutually exclusive.")
    with args.snapshot.open(encoding="utf-8") as snapshot:
        corpus = json.load(snapshot)
    search = KeywordSearch(corpus["issues"])
    if args.issue is not None:
        if args.issue not in search.issues:
            parser.error(f"Issue #{args.issue} is missing from the snapshot.")
        for number in search.search(args.issue, limit=5):
            print(f'#{number} {search.issues[number]["title"]}')
        return
    pairs = chronological_pairs(corpus["pairs"], search.issues)
    cutoff = len(pairs) * 4 // 5
    results = evaluate_splits(search, pairs, cutoff)
    if args.compare:
        if not pairs:
            parser.error("Comparison requires at least one duplicate pair.")
        from semantic_search import SemanticSearch

        semantic = SemanticSearch(
            search.issues, [pair["duplicate"] for pair in pairs], args.cache_dir
        )
        results = {"keyword": results, "semantic": evaluate_splits(semantic, pairs, cutoff)}
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
