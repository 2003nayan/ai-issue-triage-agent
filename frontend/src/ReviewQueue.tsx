import { useCallback, useEffect, useState, type FormEvent } from 'react';

type Suggestion = {
  type: string;
  priority: 'low' | 'medium' | 'high' | 'critical';
  labels: string[];
  reply: string;
  impact: string | null;
  ignored_instructions?: string[];
};

type Run = {
  job_id: string;
  run_id: string | null;
  status: 'queued' | 'running' | 'done' | 'failed';
  repo: string;
  number: number;
  title: string;
  result: {
    matches: { number: number; title: string }[];
    judgment: { verdict: 'duplicate' | 'new' | 'unsure'; duplicate_of: number | null; reason: string };
    judge_available: boolean;
    suggestion: Suggestion | null;
  } | null;
  review_status: 'pending' | 'approved' | 'rejected' | null;
  posted: { reply: string; labels: string[]; comment_url: string } | null;
};

type Queue = { repo: string; corpus_repo: string; allowed_labels: string[]; last_synced_at: string | null; runs: Run[] };

const TOKEN_KEY = 'triage-admin-token';
const verdictNames = { duplicate: 'Likely duplicate', new: 'No duplicate identified', unsure: 'Unsure' };

async function call(path: string, token: string, method: 'GET' | 'POST' = 'GET', body?: unknown) {
  const response = await fetch(path, {
    method,
    headers: { Authorization: `Bearer ${token}`, ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(30_000),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof data.detail === 'string' ? data.detail : 'Check the reply and labels.';
    throw new Error(response.status === 422 ? `Not posted. ${detail}` : detail);
  }
  return data;
}

function RunCard({ run, queue, token, onChange }: { run: Run; queue: Queue; token: string; onChange: () => void }) {
  const suggestion = run.result?.suggestion;
  const [reply, setReply] = useState(suggestion?.reply ?? '');
  const [labels, setLabels] = useState<string[]>(suggestion?.labels ?? []);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const sandboxUrl = `https://github.com/${run.repo}/issues/${run.number}`;
  const corpusUrl = (number: number) => `https://github.com/${queue.corpus_repo}/issues/${number}`;

  async function act(action: 'approve' | 'reject') {
    setBusy(true);
    setError('');
    try {
      await call(`/api/runs/${run.run_id}/${action}`, token, 'POST', action === 'approve' ? { reply, labels } : undefined);
      onChange();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Request failed');
    } finally {
      setBusy(false);
    }
  }

  const toggle = (label: string) =>
    setLabels((current) => current.includes(label) ? current.filter((item) => item !== label) : [...current, label]);
  const statusText = run.status !== 'done' ? run.status : run.review_status;

  return (
    <li className={`run ${statusText}`}>
      <div className="group-heading">
        <a className="issue-link" href={sandboxUrl}><span>#{run.number}</span>{run.title}</a>
        <span className={`run-status ${statusText}`}>{statusText === 'pending' ? 'awaiting review' : statusText}</span>
      </div>
      {run.result && <div className={`verdict ${run.result.judgment.verdict}`}>
        <h3>{run.result.judge_available ? verdictNames[run.result.judgment.verdict] : 'Judge unavailable'}</h3>
        <p>{run.result.judgment.reason}</p>
        {run.result.judgment.duplicate_of !== null &&
          <a href={corpusUrl(run.result.judgment.duplicate_of)}>{queue.corpus_repo}#{run.result.judgment.duplicate_of}</a>}
      </div>}
      {run.result && run.result.matches.length > 0 && <div className="matches">
        <h3>Similar issues</h3>
        <ul>{run.result.matches.map(({ number, title }) => <li key={number}>
          <a href={corpusUrl(number)}><span>{queue.corpus_repo}#{number}</span>{title}</a>
        </li>)}</ul>
      </div>}
      {suggestion && <p className="note">
        Suggested {suggestion.type}, <span className={`priority ${suggestion.priority}`}>{suggestion.priority}</span> priority
        {suggestion.impact && <> because <q>{suggestion.impact}</q></>}
      </p>}
      {suggestion?.ignored_instructions && suggestion.ignored_instructions.length > 0 && <div className="ignored" role="note">
        Ignored text aimed at the triage bot: {suggestion.ignored_instructions.map((text) => <q key={text}>{text} </q>)}
      </div>}
      {run.review_status === 'pending' && <div className="review">
        <fieldset className="label-picker">
          <legend>Labels to apply</legend>
          {queue.allowed_labels.map((label) => <label key={label} className={labels.includes(label) ? 'on' : ''}>
            <input type="checkbox" checked={labels.includes(label)} onChange={() => toggle(label)} disabled={busy} />{label}
          </label>)}
        </fieldset>
        <label htmlFor={`reply-${run.run_id}`}>Reply to post</label>
        <textarea id={`reply-${run.run_id}`} className="reply" value={reply} disabled={busy}
          onChange={(event) => setReply(event.target.value)} placeholder="Write a reply for the reporter" />
        <p className="note">Issue numbers like #123 are posted as <code>{queue.corpus_repo}#123</code> text, so the real project is not notified.</p>
        {error && <p className="message" role="alert">{error}</p>}
        <div className="reply-actions">
          <button type="button" className="primary" disabled={busy || !reply.trim()} onClick={() => act('approve')}>
            {busy ? 'Posting…' : 'Approve and post'}
          </button>
          <button type="button" className="example" disabled={busy} onClick={() => act('reject')}>Reject</button>
        </div>
      </div>}
      {run.posted && <p className="note">
        Posted with labels {run.posted.labels.join(', ') || 'none'}. <a href={run.posted.comment_url}>View comment</a>
      </p>}
    </li>
  );
}

export function ReviewQueue() {
  const [token, setToken] = useState(() => sessionStorage.getItem(TOKEN_KEY) ?? '');
  const [draftToken, setDraftToken] = useState('');
  const [queue, setQueue] = useState<Queue | null>(null);
  const [error, setError] = useState('');
  const [syncing, setSyncing] = useState(false);

  const load = useCallback(async () => {
    if (!token) return;
    try {
      setQueue(await call('/api/runs', token));
      setError('');
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Request failed');
      if (reason instanceof Error && reason.message === 'Enter the admin token.') {
        sessionStorage.removeItem(TOKEN_KEY);
        setToken('');
      }
    }
  }, [token]);

  useEffect(() => { void load(); }, [load]);
  const working = queue?.runs.some((run) => run.status === 'queued' || run.status === 'running');
  useEffect(() => {
    if (!working) return;
    const timer = setInterval(() => void load(), 3000);
    return () => clearInterval(timer);
  }, [working, load]);

  function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    sessionStorage.setItem(TOKEN_KEY, draftToken.trim());
    setToken(draftToken.trim());
    setDraftToken('');
  }

  async function sync() {
    setSyncing(true);
    try {
      await call('/api/sandbox/sync', token, 'POST');
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Sync failed');
    } finally {
      setSyncing(false);
    }
  }

  if (!token) {
    return <section className="panel">
      <form className="repo-form" onSubmit={signIn}>
        <label htmlFor="admin-token">Admin token</label>
        <div className="repo-row">
          <input id="admin-token" type="password" value={draftToken} autoComplete="off"
            onChange={(event) => setDraftToken(event.target.value)} />
          <button className="primary" disabled={!draftToken.trim()}>Open queue</button>
        </div>
        {error && <p className="message" role="alert">{error}</p>}
        <p className="privacy">Only maintainers can review runs. The token stays in this browser tab.</p>
      </form>
    </section>;
  }

  return (
    <section className="panel">
      <div className="panel-heading">
        <h2>{queue ? <a href={`https://github.com/${queue.repo}/issues`}>{queue.repo}</a> : 'Review queue'}</h2>
        <div className="reply-actions">
          {queue?.last_synced_at && <span>Checked {new Date(queue.last_synced_at).toLocaleTimeString()}</span>}
          <button type="button" className="example" onClick={sync} disabled={syncing}>{syncing ? 'Checking…' : 'Check for new issues'}</button>
          <button type="button" className="example" onClick={() => { sessionStorage.removeItem(TOKEN_KEY); setToken(''); setQueue(null); }}>Sign out</button>
        </div>
      </div>
      {error && <p className="message" role="alert">{error}</p>}
      {queue && queue.runs.length === 0 && <p className="message">No sandbox issues yet. Open an issue in {queue.repo}, then check for new issues.</p>}
      {queue && <ul className="groups">
        {queue.runs.map((run) => <RunCard key={`${run.job_id}-${run.review_status}`} run={run} queue={queue} token={token} onChange={load} />)}
      </ul>}
    </section>
  );
}
