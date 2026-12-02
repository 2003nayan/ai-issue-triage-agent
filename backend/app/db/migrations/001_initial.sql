create extension if not exists vector;

create table repos (
  id bigserial primary key,
  full_name text unique not null,
  corpus_repo_id bigint references repos(id),
  last_synced_at timestamptz
);

create table issues (
  id bigserial primary key,
  repo_id bigint not null references repos(id),
  number int not null,
  title text not null,
  report text not null,
  labels text[] not null default '{}',
  state text,
  created_at timestamptz,
  embedding vector(384),
  unique (repo_id, number)
);

create table webhook_deliveries (
  delivery_id text primary key,
  received_at timestamptz not null default now()
);

create table jobs (
  id uuid primary key default gen_random_uuid(),
  kind text not null,
  issue_id bigint references issues(id),
  input jsonb not null,
  status text not null default 'queued' check (status in ('queued', 'running', 'done', 'failed')),
  attempts int not null default 0,
  error text,
  run_after timestamptz not null default now(),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index jobs_queue on jobs (run_after) where status = 'queued';

create table triage_runs (
  id uuid primary key default gen_random_uuid(),
  job_id uuid not null unique references jobs(id),
  result jsonb not null,
  latency_ms int not null,
  review_status text not null default 'pending' check (review_status in ('pending', 'approved', 'rejected')),
  reviewed_at timestamptz,
  created_at timestamptz not null default now()
);

create table llm_cache (
  key text primary key,
  response jsonb not null,
  created_at timestamptz not null default now()
);
