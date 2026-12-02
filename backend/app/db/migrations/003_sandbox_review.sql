alter table triage_runs add column posted jsonb;
create unique index jobs_one_per_sandbox_issue on jobs (issue_id) where kind = 'sandbox';
