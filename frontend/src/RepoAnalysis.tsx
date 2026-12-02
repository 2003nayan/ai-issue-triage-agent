import { useState, type FormEvent } from 'react';

type Issue = { number: number; title: string; state: string };
type Member = Issue & { score: number; tier: 'near_identical' | 'similar' };
type Group = { canonical: Issue; members: Member[]; summary?: string; same_problem?: number[]; low_detail?: boolean };

type Analysis = {
  repo: string;
  analyzed: number;
  skipped_pull_requests: number;
  limited: boolean;
  too_short: number;
  thresholds: { group: number; near_identical: number };
  groups_count: number;
  grouped_issues: number;
  possible_duplicates: number;
  near_identical: number;
  unique_issues: number;
  checked_groups: number;
  low_detail_groups: number;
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
  fetching: 'Fetching issues from GitHub',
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
  const confirmed = new Set(group.same_problem ?? []);
  return (
    <li className={group.low_detail ? 'group low-detail' : 'group'}>
      <div className="group-heading">
        <h3>{group.members.length + 1} issues{group.low_detail ? ' · low detail' : ''}</h3>
        <span className="score">top score {group.members[0].score.toFixed(2)}</span>
      </div>
      {group.summary && <p className="group-summary">{group.summary}</p>}
      <p className="canonical-label">Earliest report</p>
      <a className="issue-link" href={url(group.canonical.number)}>
        <span>#{group.canonical.number}</span>{group.canonical.title}
        <em className={`state ${group.canonical.state}`}>{group.canonical.state}</em>
      </a>
      <ul className="members">
        {group.members.map((member) => <li key={member.number}>
          <a className="issue-link" href={url(member.number)}>
            <span>#{member.number}</span>{member.title}
            <em className={`state ${member.state}`}>{member.state}</em>
          </a>
          <span className={`score ${member.tier}`} title="Cosine similarity to the earliest report">
            {member.score.toFixed(2)}{member.tier === 'near_identical' ? ' · near-identical' : ''}
          </span>
          {confirmed.has(member.number) && <span className="confirmed">same problem</span>}
        </li>)}
      </ul>
    </li>
  );
}

function Report({ analysis }: { analysis: Analysis }) {
  const stats = [
    ['Issues analyzed', analysis.analyzed],
    ['Similar groups', analysis.groups_count],
    ['Possible duplicates', analysis.possible_duplicates],
    ['Near-identical', analysis.near_identical],
    ['Likely unique', analysis.unique_issues],
  ] as const;
  const { group, near_identical: nearIdentical } = analysis.thresholds;
  return (
    <div className="analysis" aria-live="polite">
      <h2><a href={`https://github.com/${analysis.repo}`}>{analysis.repo}</a></h2>
      <dl className="stats">
        {stats.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
      </dl>
      {analysis.confirmed_same_problem !== null && <p className="note">
        The AI checked the {analysis.checked_groups} largest groups and found {analysis.confirmed_same_problem} later
        report{analysis.confirmed_same_problem === 1 ? '' : 's'} describing the same problem as an earlier one.
        {analysis.low_detail_groups > 0 && ` ${analysis.low_detail_groups} group${analysis.low_detail_groups === 1
          ? ' contains' : 's contain'} empty templates or placeholder text and ${analysis.low_detail_groups === 1
          ? 'is' : 'are'} listed last.`}
      </p>}
      <p className="note">
        Scores are the cosine similarity between reports, from 0 to 1. Issues at {group.toFixed(2)} or above are grouped
        with the earliest similar report; {nearIdentical.toFixed(2)} or above is near-identical. Similar groups are
        candidates for review, not confirmed duplicates.
        {analysis.too_short > 0 && ` ${analysis.too_short} reports were too short to compare.`}
        {analysis.skipped_pull_requests > 0 && ` ${analysis.skipped_pull_requests} pull requests were skipped.`}
        {analysis.limited && ' GitHub stopped the download early, so only the newest issues were analyzed.'}
      </p>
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
    setStatus('Queued…');
    try {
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
            <button className="primary" disabled={pending || !repoUrl.trim()}>{pending ? 'Analyzing…' : 'Analyze'}</button>
          </div>
          <div className="reply-actions">
            <button type="button" className="example" disabled={pending}
              onClick={() => setRepoUrl('https://github.com/microsoft/vscode')}>Use microsoft/vscode</button>
            <span>Public repositories only. The newest issues are analyzed, up to a limit.</span>
          </div>
        </form>
      </section>
      <section className="panel results" aria-busy={pending}>
        {error && <p className="message" role="alert">{error}</p>}
        {pending && <p className="message" role="status">{status}</p>}
        {!error && !pending && !analysis &&
          <p className="message">Groups of similar issues, their similarity scores, and counts will appear here.</p>}
        {analysis && <Report analysis={analysis} />}
      </section>
    </>
  );
}
