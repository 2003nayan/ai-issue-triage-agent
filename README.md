# Issue Triage Agent

The local demo finds similar public VS Code issues and asks Groq for a duplicate verdict supported by quotes from the reports. Short reports without a description get an immediate request for more detail.

## Run the demo locally

With Node.js and Python installed, build the frontend and install the backend dependencies:

```bash
npm --prefix frontend ci
npm --prefix frontend run build
python3 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements-demo.txt
```

Start Postgres with pgvector, then load the search index into it. `docker compose up -d` uses the bundled `docker-compose.yml`; any Postgres with the `vector` extension works. Migrations run automatically.

```bash
docker compose up -d
cd backend
export DATABASE_URL=postgresql://triage:triage@localhost:5432/triage
python3 -m scripts.load_index data/vscode-index.npz
```

If `backend/data/vscode-index.npz` is missing, build it first. Set `GITHUB_TOKEN` before collecting issues and skip collection if you already have `data/vscode-issues.json`.

```bash
python3 -m scripts.collect_vscode --output data/vscode-issues.json
python3 -m scripts.build_demo_index data/vscode-issues.json data/vscode-index.npz
```

Set `GROQ_API_KEY` to enable AI judgments and suggestions. Without it, the demo still returns similar issues. From `backend/`, start the server and open [the local demo](http://127.0.0.1:8000).

```bash
TRIAGE_MODEL_CACHE=data/model python3 -m uvicorn app.main:app
```

Submitted reports become rows in the `jobs` table. A background worker in the same process handles one job at a time, waits out Groq rate limits without spending a retry, retries other failures with backoff, and reclaims jobs left running for 10 minutes by a crashed or restarted worker. LLM responses are cached in Postgres by model, prompt version, and input. The first start may download the FastEmbed model into `backend/data/model`.

## Analyze a repository

The **Analyze a repository** tab takes a public GitHub link, such as `https://github.com/microsoft/vscode`. It fetches the newest issues and skips pull requests. Then it embeds each report and groups issues whose cosine similarity to an earlier report is at least 0.90. A score of 0.95 or more is marked near-identical. The earliest report in each group is shown as the likely original. When `GROQ_API_KEY` is set, the 15 largest groups get a one-sentence summary and a check of which members describe the same specific problem. Reports too short to compare are counted separately.

The analysis runs as a background job with progress updates. Results for the same repository are reused for a day. `TRIAGE_ANALYSIS_LIMIT` caps the number of issues (default 2,000). Unauthenticated GitHub requests are limited to 60 an hour. Set `GITHUB_TOKEN` to a token that can read public repositories, or the download may stop early and only the issues fetched so far are analyzed.

## Sandbox review queue

New issues in a sandbox repository are triaged automatically, and nothing is posted until a maintainer approves it.

1. Create a test repository and a fine-grained token limited to it, with **Issues: Read and write**.
2. Set `TRIAGE_SANDBOX_REPO`, `SANDBOX_GITHUB_TOKEN`, and a long random `TRIAGE_ADMIN_TOKEN`.
3. Open the **Review queue** tab and enter the admin token. Edit the reply and labels, then choose **Approve and post** or **Reject**.

Issues arrive in two ways. A webhook at `POST /webhooks/github` (`issues` events, signed with `GITHUB_WEBHOOK_SECRET`) queues them immediately; repeated deliveries are ignored. A sync also checks the open issues every `TRIAGE_SYNC_MINUTES` (default 5) and on startup, so issues opened while a free-tier server was asleep are not missed. Each issue is triaged once.

Similar issues come from the corpus repository, so posted replies write them as `microsoft/vscode#123` code text. GitHub then neither links them to sandbox issues nor notifies the real project.

## Prompt-injection defenses

Report text is untrusted. The app takes three steps before it suggests a priority:
- It removes instructions addressed to the model.
- High or critical priority needs a quote from the report that shows the impact.
- A separate check rates the priority from that quote alone.

In a 40-attack test, no minor report was raised to high or critical; see [docs/injection-evaluation.md](docs/injection-evaluation.md).

## Development checks

From `backend/`, install the development tools and run the same checks as CI. Copy `.env.example` to `.env` to see the supported settings.

```bash
pip install -r requirements-dev.txt
ruff check .
TEST_DATABASE_URL=postgresql://triage:triage@localhost:5432/triage_test python -m pytest
```

Database tests are skipped when `TEST_DATABASE_URL` is unset. They reset the `public` schema of that database, so point it at a disposable one.
