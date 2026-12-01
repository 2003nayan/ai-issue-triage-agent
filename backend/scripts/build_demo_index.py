"""Build the reusable demo search index from a local issue snapshot."""

import argparse
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
from fastembed import TextEmbedding

from .evaluate import issue_text
from .semantic_search import MODEL, embed_documents


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("index", type=Path)
    parser.add_argument("--cache-dir", type=Path)
    args = parser.parse_args()
    if args.index.exists():
        parser.error("Choose a new path for the index.")
    with args.snapshot.open(encoding="utf-8") as source:
        snapshot = json.load(source)
    if snapshot["repository"] != "microsoft/vscode":
        parser.error("The demo expects a microsoft/vscode snapshot.")
    issues = sorted(snapshot["issues"], key=lambda issue: issue["number"])
    if not issues:
        parser.error("The snapshot must contain issues.")
    texts = [issue_text(issue) for issue in issues]
    model = TextEmbedding(MODEL, cache_dir=args.cache_dir, threads=4)
    documents = embed_documents(model, texts)
    with NamedTemporaryFile(dir=args.index.parent, delete=False) as output:
        temp_path = Path(output.name)
        try:
            np.savez_compressed(
                output,
                numbers=[issue["number"] for issue in issues],
                titles=[issue["title"] for issue in issues],
                reports=[text[:1800] for text in texts],
                documents=documents,
                model=MODEL,
            )
            output.flush()
            args.index.hardlink_to(temp_path)
        finally:
            temp_path.unlink()
    print(f"Saved {len(issues)} issues to {args.index}")


if __name__ == "__main__":
    main()
