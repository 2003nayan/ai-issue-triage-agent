# AI Issue Triage Agent: Architecture and Build Plan

Version 1.0 · 29 Nov 2026 · Free-tier limits change, so re-check them before building.

## 1. Product definition

**Problem:** maintainers spend time finding duplicate issues, labelling new ones and writing first replies.

**Solution:** for each new issue, the system finds similar older issues, judges duplication, explains why, suggests type and priority, and drafts a reply. A human approves before anything is posted.

| In scope (v1) | Out of scope (v1) |
|---|---|
| One corpus repo (read only) and one sandbox repo you own | Installing on repos you don't control |
| Duplicate search, judgment, labels, draft reply | Auto-closing or auto-posting |
| Public "paste an issue" demo | Multi-user accounts, billing |
| Measured evaluation | Fine-tuning models |

**Success criteria**
- Retrieval beats a keyword-search baseline on Recall@5 on unseen test data.
- Duplicate judgment has reported precision and recall.
- A visitor can try the live demo without signing in.
- Running cost is zero.

## 2. Architecture

```mermaid
flowchart LR
  GH[GitHub sandbox repo] -- webhook --> API[FastAPI on Render]
  UI[React static site] -- REST --> API
  API --> W[In-process job worker]
  W --> EMB[FastEmbed ONNX]
  W --> DB[(Supabase Postgres + pgvector)]
  W --> LLM[Groq API]
  UI -- admin approves --> API
  API -- comment and labels --> GH
  ING[Ingestion script on laptop] -- reads --> CORPUS[GitHub corpus repo]
  ING --> DB
```

### Key decisions

| Decision | Choice | Reason | Revisit when |
|---|---|---|---|
| Service shape | One FastAPI service | Simple, fits free hosting | Jobs block API requests |
| Queue | `jobs` table + in-process worker | Render's free tier has no background worker type | You move to paid hosting |
| Embeddings | `BAAI/bge-small-en-v1.5` (384 dim) via FastEmbed | Small, local, MIT licence | Memory test fails or recall is weak |
| Vector search | pgvector, exact cosine search | Accurate and fast enough for about 10k issues | Query latency becomes a problem (add HNSW) |
| Orchestration | Plain Python, no agent framework | Easy to debug and explain in interviews | The flow gains many branches |
| LLM access | Own `LLMClient` interface | Swap Groq for Ollama locally | Not needed |

## 3. Triage pipeline

1. **Normalise:** title + body. Remove HTML comments, long logs, and issue references (`#123`, issue URLs). Truncate to a token budget.
2. **Embed** the text. Cache by content hash.
3. **Retrieve** the top 20 older issues by cosine similarity. Later, test hybrid search (vector + Postgres full text, merged with reciprocal rank fusion) and keep it only if it scores better.
4. **Judge** the top 5 with `openai/gpt-oss-120b`.
5. **Investigate** only if confidence is borderline (start with 0.4 to 0.7, tune on dev data). The model may call `get_issue(number)` or `search_issues(query)`, at most 2 tool calls, then judges again.
6. **Classify and draft** with `openai/gpt-oss-20b`: type, priority, labels, reply.
7. **Validate** with Pydantic, save the run, show it for approval.

Groq does not currently support tool use together with Structured Outputs. So step 5 is a tool call request **without** a response schema, followed by a separate schema-constrained judgment **without** tools.

**Judge output**
```json
{
  "verdict": "duplicate | related | new | unsure",
  "duplicate_of": 123,
  "confidence": 0.0,
  "reason": "max 60 words",
  "evidence": ["short matching detail"]
}
```
`duplicate_of` is nullable and must be one of the retrieved issue numbers. Check this in code. Treat `confidence` as a score to calibrate on dev data, not a true probability.

**Failure handling**

| Failure | Behaviour |
|---|---|
| HTTP 429 | Wait for `retry-after`, keep the job queued |
| Invalid output | Retry once, then mark `needs_review` |
| LLM unavailable | Show similar issues without a judgment |
| Service restarts | On startup, reset stale `running` jobs to `queued` |

## 4. Free-tier capacity

Groq's listed limits for each gpt-oss model: 30 requests/min, 1,000 requests/day, 8K tokens/min, 200K tokens/day. Check your account's limits page.

The token figures below are **estimates**. Measure real usage in week 3.

| Item | Estimate |
|---|---|
| Judge call (issue + 5 truncated candidates + output) | about 4.5K tokens |
| Extra for a borderline case (tool step + second judgment) | about 7K tokens |
| Average if 25% are borderline | about 6.25K tokens |
| Triages per day on the 120b model | about 32 |
| Judge evaluation, 100 queries without the tool step | about 450K tokens, so run it over 3 days |

Consequences:
- Roughly one judgment per minute. The UI must show a queued state.
- Cache every LLM response by (model, prompt version, input hash).
- Precompute results for the sample issues on the demo page.
- Cap public demo runs per IP and per day. Evaluation and demo share the same quota.

## 5. Data model

```sql
create extension if not exists vector;

create table repos (
  id bigserial primary key,
  full_name text unique not null,
  corpus_repo_id bigint references repos(id),  -- sandbox searches this corpus
  last_synced_at timestamptz
);

create table issues (
  id bigserial primary key,
  repo_id bigint not null references repos(id),
  number int not null,
  title text not null,
  body text,
  labels text[] default '{}',
  state text not null,
  state_reason text,
  created_at timestamptz not null,
  updated_at timestamptz not null,
  content_hash text not null,
  embedding vector(384),
  search tsvector generated always as
    (to_tsvector('english', title || ' ' || coalesce(body,''))) stored,
  unique (repo_id, number)
);
create index on issues using gin (search);

create table duplicate_pairs (           -- evaluation ground truth
  duplicate_id bigint references issues(id),
  canonical_id bigint references issues(id),
  split text check (split in ('dev','test')),
  primary key (duplicate_id, canonical_id)
);

create table webhook_deliveries (
  delivery_id text primary key,          -- X-GitHub-Delivery
  received_at timestamptz default now()
);

create table jobs (
  id uuid primary key default gen_random_uuid(),
  issue_id bigint references issues(id), -- null for demo runs
  input jsonb,
  status text not null default 'queued',
  attempts int not null default 0,
  run_after timestamptz default now(),
  updated_at timestamptz default now()
);

create table triage_runs (
  id uuid primary key default gen_random_uuid(),
  job_id uuid references jobs(id),
  result jsonb not null,
  candidates jsonb not null,
  model text, prompt_version text,
  tokens_in int, tokens_out int, latency_ms int,
  review_status text default 'pending',  -- pending | approved | rejected
  reviewed_at timestamptz,
  created_at timestamptz default now()
);
```

Access the database only from the backend. Enable row level security on these tables so Supabase's public API cannot expose them.

## 6. API

| Method and path | Purpose | Access |
|---|---|---|
| `POST /webhooks/github` | Verify, store, queue, return 202 | HMAC signature |
| `POST /api/demo/triage` | Queue a pasted issue | Public, rate limited |
| `GET /api/demo/jobs/{id}` | Demo status and result | Public, unguessable ID |
| `GET /api/runs` | List sandbox runs | Admin |
| `POST /api/runs/{id}/approve` | Post edited reply and labels | Admin |
| `POST /api/runs/{id}/reject` | Record rejection | Admin |
| `GET /api/metrics` | Evaluation results | Public |
| `GET /health` | Health check | Public |

Admin access in v1: one long random bearer token, typed into the UI and never built into the frontend bundle.

**Frontend pages:** Demo · Review queue · Metrics · How it works.

## 7. Evaluation (the most important part)

**Ground truth:** issues closed with `state_reason = "duplicate"`, linked to the original through the timeline's `marked_as_duplicate` event. Older issues may only have a "Duplicate of #N" comment, so parse that as a fallback and hand-check a sample.

**Gate before building:** count usable pairs in `usebruno/bruno`. Aim for at least 80. If short, try `supabase/supabase` or another active repo.

**Rules that prevent cheating**
- Search only issues created before the query issue.
- Strip issue references from the text. Do not embed comments.
- Split by time: older pairs for tuning (`dev`), newer for reporting (`test`).
- The original must exist in the corpus and be older than the duplicate.
- Edited issue bodies may hint at the answer, so inspect failures and successes by hand.

| Stage | Metrics | Compare |
|---|---|---|
| Retrieval | Recall@5, Recall@10, MRR | Keyword vs vector vs hybrid |
| Judge | Precision, recall, F1 | With and without the tool step, on a small subset |
| Labels | Per-class F1 against maintainer labels | Majority-class baseline |
| System | Latency, tokens per triage | Across prompt versions |

For judge tests, mix duplicates with non-duplicates (similar looking but not marked). Unmarked issues can still be real duplicates, so review them manually. Report sample sizes next to every number.

## 8. Security

- Verify `X-Hub-Signature-256` on the raw request body using a constant-time comparison.
- Ignore repeated delivery IDs and your bot's own events.
- **Prompt injection:** issue text is untrusted. Delimit it, give the model read-only tools, allow only listed labels, and require human approval to post.
- Render model text as plain text or sanitised Markdown.
- Use a fine-grained GitHub token limited to the sandbox repo with Issues read/write.
- Keep secrets in environment variables. Restrict CORS to your frontend.
- Cap input size. Tell demo users that text is sent to a third-party LLM, and don't paste private data.

## 9. Deployment

| Part | Host | Constraint and response |
|---|---|---|
| Frontend | Render static site | Monthly bandwidth and build limits |
| Backend | Render free web service | 512 MB RAM, 0.1 CPU: load the model once, process one job at a time |
| Database | Supabase free | 500 MB; pauses after a week of low activity: check before sharing the link |
| LLM | Groq free | See section 4 |

- **Database connection:** use Supabase's **session pooler** string (port 5432). The direct connection is IPv6 on the free plan, and Render needs IPv4.
- **Cold start:** the backend sleeps after 15 idle minutes and takes about a minute to wake. GitHub expects a response within 10 seconds and does not retry automatically. On startup, sync sandbox issues updated since `last_synced_at` and queue any that were missed.
- **Local disk** is wiped on restart, so store nothing important there. Download the embedding model during the build into a folder that ships with the deploy, and verify it is reused.
- **Ingestion** runs on your laptop with an authenticated GitHub token. The issues endpoint also returns pull requests, so filter them out. Respect API rate limits.

**Environment variables**
```
DATABASE_URL=
GROQ_API_KEY=
GITHUB_TOKEN=
GITHUB_WEBHOOK_SECRET=
ADMIN_TOKEN=
ALLOWED_ORIGIN=
VITE_API_URL=          # frontend only, not a secret
```

## 10. Repository structure

```
issue-triage-agent/
  backend/
    app/
      main.py  config.py
      api/          # webhooks, demo, runs, metrics
      services/     # embed, retrieve, judge, draft, github
      llm/          # client interface, groq, ollama
      prompts/      # versioned prompt files
      db/           # queries, migrations
      worker.py
    scripts/        # ingest.py, build_pairs.py, evaluate.py
    tests/
  frontend/         # React + TypeScript (Vite)
  docs/             # architecture, evaluation report
  .github/workflows/ci.yml
  .env.example  docker-compose.yml  README.md
```

## 11. Roadmap

Estimate: about 6 weeks at 8 to 10 hours a week.

| Week | Build | Done when |
|---|---|---|
| 1 | Repo, local Postgres + pgvector, ingestion, pair extraction | At least 80 verified pairs |
| 2 | Memory test, embeddings, keyword and vector search, retrieval evaluation | Results table exists; memory fits with headroom (target peak under 400 MB) |
| 3 | Judge, classify, draft, caching, judge evaluation | Precision and recall reported; token use measured |
| 4 | Job worker, API, webhook, tool step, GitHub posting | A sandbox issue goes from webhook to approved comment |
| 5 | React UI and deployment | Live demo works from a phone, including after a cold start |
| 6 | Tests, CI, security checks, README, video | A stranger can understand and try it in 2 minutes |

**If memory doesn't fit:** try `all-MiniLM-L6-v2` or a quantised model first, then consider another host. Changing models means re-embedding every issue.

**If time runs short:** cut the tool step and webhook last-mile features before cutting evaluation. Without the tool step, describe it as an AI pipeline rather than an agent.

## 12. Testing

- Unit: text cleaning, reference stripping, signature check, output validation.
- Integration: webhook to saved run, with a fake LLM client.
- Adversarial: issues containing instructions aimed at the model.
- Regression: rerun evaluation after any prompt or model change.

## 13. Portfolio and LinkedIn

- README: problem, demo link, architecture diagram, results table, limitations, setup.
- A 60 to 90 second demo video.
- One post on what failed and how you fixed it.
- Resume line, filled only with measured results:
  > Built and deployed an AI issue triage system (FastAPI, pgvector, React, Groq) that retrieved the original of a duplicate issue in the top 5 for **[X]%** of **[N]** test cases, versus **[Y]%** for keyword search.

## 14. First session checklist

- [ ] Create the GitHub repo and a sandbox repo
- [ ] Get Groq and GitHub tokens
- [ ] Start Postgres with pgvector locally
- [ ] Write `ingest.py` for 100 issues
- [ ] Count duplicate pairs in the corpus repo

## References

- Groq rate limits: https://console.groq.com/docs/rate-limits
- Groq structured outputs: https://console.groq.com/docs/structured-outputs
- GitHub webhook practices: https://docs.github.com/webhooks/using-webhooks/best-practices-for-using-webhooks
- GitHub webhook retries (Hookdeck): https://hookdeck.com/webhooks/github
- Render free tier: https://render.com/docs/free
- Supabase connection modes: https://supabase.com/docs/reference/postgres/connection-strings
- FastEmbed models: https://qdrant.tech/documentation/embeddings/fastembed/
