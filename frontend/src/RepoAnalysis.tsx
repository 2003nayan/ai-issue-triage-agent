import { useState, type FormEvent } from 'react';
import { waitForBackend } from './backend';

type Issue = { number: number; title: string };
type Member = Issue & { tier: 'near_identical' | 'similar' };
type Group = { canonical: Issue; members: Member[]; summary?: string; same_problem?: number[]; low_detail?: boolean };

type Analysis = {
  repo: string;
  analyzed: number;
  skipped_pull_requests: number;
  limited: boolean;
  too_short: number;
  thresholds: { group: number; near_identical: number };
  groups_count: number;
  possible_duplicates: number;
  unique_issues: number;
  checked_groups: number;
  confirmed_same_problem: number | null;
  groups: Group[];
};

type AnalysisJob = {
  status: 'queued' | 'running' | 'done' | 'failed';
  queued_ahead: number;
  progress: { stage: 'fetching' | 'embedding' | 'grouping' | 'summarizing'; done: number; total: number | null } | null;
  error: string | null;
  result: Analysis | null;
};

const stageNames = {
  fetching: 'Fetching open issues from GitHub',
  embedding: 'Comparing reports',
  grouping: 'Grouping similar issues',
  summarizing: 'Summarizing the largest groups',
};

function progressText(job: AnalysisJob) {
  if (job.status === 'queued') {
    return `Queued${job.queued_ahead ? ` behind ${job.queued_ahead} job${job.queued_ahead === 1 ? '' : 's'}` : ''}…`;
  }
  if (!job.progress) return 'Starting…';
  const { stage, done, total } = job.progress;
  if (stage === 'fetching') return `${stageNames.fetching}: ${done} so far…`;
  return total ? `${stageNames[stage]}: ${done} of ${total}…` : `${stageNames[stage]}…`;
}

function GroupCard({ group, repo }: { group: Group; repo: string }) {
  const url = (number: number) => `https://github.com/${repo}/issues/${number}`;
  const aiMatches = new Set(group.same_problem ?? []);
  return (
    <li className={group.low_detail ? 'group low-detail' : 'group'}>
      <h3>{group.members.length + 1} similar reports</h3>
      {group.low_detail && <p className="note">These reports have little detail. A shared template can make them look similar.</p>}
      {group.summary && <p className="group-summary">{group.summary}</p>}
      <p className="canonical-label">Start here · Earliest report in this group</p>
      <a className="issue-link" href={url(group.canonical.number)}>
        <span>#{group.canonical.number}</span>{group.canonical.title}
      </a>
      <ul className="members">
        {group.members.map((member) => <li key={member.number}>
          <a className="issue-link" href={url(member.number)}>
            <span>#{member.number}</span>{member.title}
          </a>
          {member.tier === 'near_identical' && <span className="strong-match">Very close match</span>}
          {aiMatches.has(group.canonical.number) && aiMatches.has(member.number) &&
            <span className="confirmed">AI flagged the same problem</span>}
        </li>)}
      </ul>
    </li>
  );
}

function Report({ analysis }: { analysis: Analysis }) {
  const stats = [
    ['Open issues scanned', analysis.analyzed],
    ['Groups to review', analysis.groups_count],
    ['Possible duplicates', analysis.possible_duplicates],
    ['No close match', analysis.unique_issues],
  ] as const;
  const { group, near_identical: nearIdentical } = analysis.thresholds;
  return (
    <div className="analysis" aria-live="polite">
      <h2><a href={`https://github.com/${analysis.repo}`}>{analysis.repo}</a></h2>
      <dl className="stats">
        {stats.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
      </dl>
      {analysis.groups.length > 0 && <p className="note">
        Each group has an earliest report and other issues that sound like it. Start with that report, then compare the
        others to see if they describe the same bug.
      </p>}
      {analysis.limited && <p className="note">The download ended early. These results cover the open issues fetched so far.</p>}
      <details className="scan-details note">
        <summary>How matching works</summary>
        <ul>
          <li>Each match is compared with the earliest report in its group.</li>
          <li>The app groups reports with scores of {group.toFixed(2)} or higher and marks scores of
            {' '}{nearIdentical.toFixed(2)} or higher as very close matches.</li>
          {analysis.too_short > 0 && <li>Reports with too little detail to compare: {analysis.too_short}</li>}
          {analysis.skipped_pull_requests > 0 && <li>Pull requests skipped: {analysis.skipped_pull_requests}</li>}
          {analysis.confirmed_same_problem !== null &&
            <li>Groups reviewed by AI: {analysis.checked_groups}</li>}
        </ul>
      </details>
      {analysis.groups.length === 0
        ? <p className="message">No similar issues were found.</p>
        : <ol className="groups">
          {analysis.groups.map((item) => <GroupCard key={item.canonical.number} group={item} repo={analysis.repo} />)}
        </ol>}
      {analysis.groups_count > analysis.groups.length &&
        <p className="note">Showing the {analysis.groups.length} largest of {analysis.groups_count} groups.</p>}
    </div>
  );
}

export function RepoAnalysis() {
  const [repoUrl, setRepoUrl] = useState('');
  const [pending, setPending] = useState(false);
  const [status, setStatus] = useState('');
  const [error, setError] = useState('');
  const [analysis, setAnalysis] = useState<Analysis | null>(null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!repoUrl.trim() || pending) return;
    setError('');
    setAnalysis(null);
    setPending(true);
    setStatus('Connecting to the analysis service…');
    try {
      await waitForBackend();
      const response = await fetch('/api/analyses', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ repo_url: repoUrl }),
        signal: AbortSignal.timeout(15_000),
      });
      if (response.status === 422 || response.status === 429) {
        const body = await response.json();
        setError(typeof body.detail === 'string' ? body.detail : 'Enter a GitHub repository link.');
        return;
      }
      if (!response.ok) throw new Error('Request failed');
      const { job_id: jobId } = await response.json();
      setStatus('Queued…');
      while (true) {
        const poll = await fetch(`/api/analyses/${jobId}`, { signal: AbortSignal.timeout(15_000) });
        if (!poll.ok) throw new Error('Request failed');
        const job: AnalysisJob = await poll.json();
        if (job.status === 'done' && job.result) {
          setAnalysis(job.result);
          return;
        }
        if (job.status === 'failed') {
          setError(job.error ?? 'The analysis failed. Try again later.');
          return;
        }
        setStatus(progressText(job));
        await new Promise((resolve) => setTimeout(resolve, 2000));
      }
    } catch {
      setError('Couldn’t analyze this repository. Check your connection and try again.');
    } finally {
      setPending(false);
    }
  }

  return (
    <>
      <section className="panel">
        <form className="repo-form" onSubmit={submit}>
          <label htmlFor="repo">GitHub repository</label>
          <div className="repo-row">
            <input id="repo" value={repoUrl} maxLength={300} required disabled={pending}
              onChange={(event) => setRepoUrl(event.target.value)} placeholder="https://github.com/owner/name" />
            <button className="primary" disabled={pending || !repoUrl.trim()}>
              {pending ? 'Checking…' : 'Find similar issues'}
            </button>
          </div>
          <div className="reply-actions">
            <button type="button" className="example" disabled={pending}
              onClick={() => setRepoUrl('https://github.com/microsoft/vscode')}>Use microsoft/vscode</button>
            <span>Checks the newest open issues in public repositories.</span>
          </div>
        </form>
      </section>
      <section className="panel" aria-busy={pending} hidden={!error && !pending && !analysis}>
        {error && <p className="message" role="alert">{error}</p>}
        {pending && <p className="message" role="status">{status}</p>}
        {analysis && <Report analysis={analysis} />}
      </section>
    </>
  );
}
