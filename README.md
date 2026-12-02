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

If `backend/data/vscode-index.npz` already exists, skip straight to starting the server. The GitHub token is only needed to download a fresh issue snapshot.

To build a missing index, run the following from the repository root. Set `GITHUB_TOKEN` before collecting issues and skip collection if you already have `data/vscode-issues.json`.

```bash
mkdir -p backend/data
cd backend
python3 -m scripts.collect_vscode --output data/vscode-issues.json
python3 -m scripts.build_demo_index data/vscode-issues.json data/vscode-index.npz
```

Set `GROQ_API_KEY` in the backend shell to enable AI judgments. Without it, the demo still returns similar issues. From `backend/`, start the server and open [the local demo](http://127.0.0.1:8000).

```bash
TRIAGE_MODEL_CACHE=data/model python3 -m uvicorn app.main:app
```

The first start may download the FastEmbed model. The command above stores it under `backend/data/model` for later starts. Set `TRIAGE_INDEX_PATH` to use an index at a different location. The index contains public issue text and stays local.

## Development checks

From `backend/`, install the development tools and run the same checks as CI. Copy `.env.example` to `.env` to see the supported settings.

```bash
pip install -r requirements-dev.txt
ruff check .
python -m pytest
```
