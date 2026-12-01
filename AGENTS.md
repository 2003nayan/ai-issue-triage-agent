# Repository Guidelines

## Project Structure

The project is in the planning stage. [AI_Issue_Triage_Agent_Plan.md](AI_Issue_Triage_Agent_Plan.md) defines the architecture, data model, API, and roadmap. The planned layout is:

- `backend/app/` for the FastAPI API, worker, triage services, LLM clients, versioned prompts, and database migrations.
- `backend/scripts/` for issue ingestion, duplicate-pair extraction, and evaluation. Put backend tests in `backend/tests/`.
- `frontend/` for the React and TypeScript Vite app. Use `docs/` for architecture notes and evaluation results.

## Local Development

Start with local Postgres and pgvector, then ingest a small issue sample and count usable duplicate pairs. Once the application scaffold is in place, use these commands as local workflow examples:

- `docker compose up -d` from the root to start local services once Compose is configured.
- `uvicorn app.main:app --reload` from `backend/` to run the API.
- `npm run dev` and `npm run build` from `frontend/` to start Vite and build production assets.

## Coding Style

Use four-space indentation and `snake_case` for Python modules and functions. Use two spaces for TypeScript, `PascalCase` for React components, and `camelCase` for functions and variables. Keep prompts versioned under `backend/app/prompts/`. Run `ruff check .` from `backend/`; its configuration lives in `backend/pyproject.toml`.

## Testing

Use `test_*.py` for backend tests and run `python -m pytest` from `backend/` after `pip install -r requirements-dev.txt`. CI runs lint, tests, and the frontend build on every pull request. Cover text normalization, webhook signatures, and output validation. Use a fake LLM client for webhook-to-saved-run integration tests and include adversarial issue text. Rerun evaluation after prompt or model changes and report held-out metrics with sample sizes. A coverage threshold is pending.

## Commits and Pull Requests

Use short, imperative commit subjects such as `Add duplicate-pair extraction`. In pull requests, describe the change, record verification, link the relevant issue when available, and include screenshots for visible UI changes. Include evaluation results when changing retrieval or judgment behavior.

## Secrets and GitHub Writes

Keep credentials in environment variables. Use the corpus repository for read-only ingestion and require human approval before posting replies or applying labels in the sandbox repository.
