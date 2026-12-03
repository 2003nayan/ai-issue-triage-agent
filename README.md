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

The **Analyze a repository** tab takes a public GitHub link, such as `https://github.com/microsoft/vscode`. It fetches the newest open issues and skips pull requests. Then it embeds each report and groups issues whose cosine similarity to an earlier report is at least 0.90. A score of 0.95 or more is marked near-identical. The earliest report in each group is shown as the likely original. When `GROQ_API_KEY` is set, the 15 largest groups get a one-sentence summary and a check of which members describe the same specific problem. Reports too short to compare are counted separately.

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

## Deploy for free (Render + Neon)

The `Dockerfile` builds the frontend, installs the API, and bakes the embedding model into the image. One free Render web service serves both the site and the API. The container uses about 250 MB of the 512 MB free-tier memory.

1. **Database:** create a free [Neon](https://neon.tech) project and copy its connection string. Load the VS Code index into it from a machine that has `backend/data/vscode-index.npz`:
   ```bash
   cd backend && DATABASE_URL='postgresql://…neon.tech/neondb?sslmode=require' python -m scripts.load_index data/vscode-index.npz
   ```
2. **Web service:** in Render, choose **New → Blueprint** and select this repository. `render.yaml` creates the service and generates `TRIAGE_ADMIN_TOKEN` and `GITHUB_WEBHOOK_SECRET`. Enter `DATABASE_URL`, `GROQ_API_KEY`, `GITHUB_TOKEN` (read-only, for repository analysis) and `SANDBOX_GITHUB_TOKEN` when prompted.
3. **Webhook (optional):** in the sandbox repository, go to Settings → Webhooks and add `https://<service>.onrender.com/webhooks/github`. Use content type `application/json`, the generated `GITHUB_WEBHOOK_SECRET`, and the **Issues** event. Without it, the sync finds new issues within `TRIAGE_SYNC_MINUTES`.

Free Render services sleep after 15 idle minutes, and the first request then takes about a minute. To protect the free Groq quota, each visitor can queue 20 issue checks and 3 new repository analyses an hour. The whole demo is capped at 300 checks and 10 analyses a day (`TRIAGE_DEMO_HOURLY`, `TRIAGE_DEMO_DAILY`, `TRIAGE_ANALYSIS_HOURLY`, `TRIAGE_ANALYSIS_DAILY`). The hourly limit trusts the `X-Forwarded-For` header, so the daily cap is the hard limit.

## Host the frontend on Vercel

Import the GitHub repository into Vercel and set the **Root Directory** to `frontend`. Add `RENDER_BACKEND_URL` to the Vercel project's environment variables for Production and Preview. Use your Render service's public HTTPS URL, with no route suffix.

Deploy the Vercel project. The repository's `frontend/vercel.mjs` builds the Vite app and forwards `/api/*` and `/health` to Render. Keep the database credentials, GitHub tokens, Groq key, and webhook configuration on Render.

Open `/health` on the Vercel domain and verify that it returns `{"status":"ready"}`. Then open the homepage and run a repository scan. The interface loads from Vercel, while the first scan can wait for a sleeping Render instance to start.

## Development checks

From `backend/`, install the development tools and run the same checks as CI. Copy `.env.example` to `.env` to see the supported settings.

```bash
pip install -r requirements-dev.txt
ruff check .
TEST_DATABASE_URL=postgresql://triage:triage@localhost:5432/triage_test python -m pytest
```

Database tests are skipped when `TEST_DATABASE_URL` is unset. They reset the `public` schema of that database, so point it at a disposable one.
