"""Collect a VS Code issue snapshot and duplicate links for evaluation."""

import argparse
import json
import os
import re
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

TRIAGE_BOTS = {"vs-code-engineering", "vscodebot", "vscodenpa"}
MAINTAINERS = {"MEMBER", "OWNER", "COLLABORATOR"}
DUPLICATE_LINK = re.compile(
    r"(?:^ */?duplicate(?: +of)?[ \t\n]+|closed automatically as a duplicate of +)"
    r"(?:#(\d+)|https://github\.com/microsoft/vscode/issues/(\d+))",
    re.IGNORECASE | re.MULTILINE,
)


def fetch(token, connection, fields, limit):
    cursor = None
    while limit:
        query = '''query($cursor: String, $size: Int!) {
          repository(owner: "microsoft", name: "vscode") {
            issues(first: $size, after: $cursor, orderBy: {field: CREATED_AT, direction: DESC} %s) {
              pageInfo { hasNextPage endCursor }
              nodes { %s }
            }
          }
        }''' % (connection, fields)
        payload = {'query': query, 'variables': {'cursor': cursor, 'size': min(limit, 100)}}
        headers = {'Authorization': f'Bearer {token}', 'Content-Type': 'application/json',
                   'User-Agent': 'issue-triage-agent'}
        request = Request('https://api.github.com/graphql', json.dumps(payload).encode(), headers)
        try:
            with urlopen(request, timeout=40) as response:
                result = json.load(response)
        except (URLError, TimeoutError) as error:
            raise SystemExit(f"GitHub query failed: {error}") from error
        if result.get('errors'):
            raise SystemExit(result['errors'][0]['message'])
        page = result['data']['repository']['issues']
        yield from page['nodes']
        if not page['pageInfo']['hasNextPage']:
            break
        cursor = page['pageInfo']['endCursor']
        limit -= len(page['nodes'])


def duplicate_targets(comments):
    targets = set()
    for comment in comments:
        author = (comment["author"] or {}).get("login", "").lower()
        if author in TRIAGE_BOTS or comment["authorAssociation"] in MAINTAINERS:
            targets.update(int(short or url) for short, url in DUPLICATE_LINK.findall(comment["body"]))
    return targets


def main():
    parser = argparse.ArgumentParser(description="Collect and link VS Code duplicate issues.")
    parser.add_argument("--limit", type=int, default=12000)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit must be positive")
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        parser.error("Set GITHUB_TOKEN before collecting issues.")
    issues = {}
    for item in fetch(token, '', 'number title body createdAt', args.limit):
        item['created_at'] = item.pop('createdAt')
        issues[item['number']] = item
    print(f"Fetched {len(issues)} issues", flush=True)
    snapshot = {"repository": "microsoft/vscode", "issues": list(issues.values()), "pairs": []}
    earliest = min(i['created_at'] for i in issues.values())
    linked = 0
    fields = """
        number createdAt
        comments(last: 15) { nodes { author { login } authorAssociation body } }
    """
    for issue in fetch(token, ', labels: ["*duplicate"], states: [CLOSED]', fields, args.limit):
        if issue['createdAt'] < earliest:
            break
        n = issue['number']
        if n not in issues:
            continue
        targets = duplicate_targets(issue["comments"]["nodes"])
        if len(targets) != 1:
            continue
        linked += 1
        target = issues.get(next(iter(targets)))
        if target and target['created_at'] < issues[n]['created_at']:
            snapshot['pairs'].append({'duplicate': n, 'original': target['number']})
    with args.output.open('x', encoding='utf-8') as output:
        json.dump(snapshot, output)
    print(f"{linked} closures linked to one original, {len(snapshot['pairs'])} usable pairs in snapshot")


if __name__ == "__main__":
    main()
