alter table jobs add column progress jsonb;
create index jobs_analysis_repo on jobs (lower(input->>'repo'), created_at desc) where kind = 'analysis';
