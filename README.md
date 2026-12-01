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

## Development checks

From `backend/`, install the development tools and run the same checks as CI. Copy `.env.example` to `.env` to see the supported settings.

```bash
pip install -r requirements-dev.txt
ruff check .
TEST_DATABASE_URL=postgresql://triage:triage@localhost:5432/triage_test python -m pytest
```

Database tests are skipped when `TEST_DATABASE_URL` is unset. They reset the `public` schema of that database, so point it at a disposable one.
