import { StrictMode, useState, type FormEvent } from 'react';
import { createRoot } from 'react-dom/client';
import { waitForBackend } from './backend';
import { RepoAnalysis } from './RepoAnalysis';
import { ReviewQueue } from './ReviewQueue';
import './style.css';

type Judgment = {
  verdict: 'duplicate' | 'new' | 'unsure';
  duplicate_of: number | null;
  reason: string;
  issue_quote: string | null;
  candidate_quote: string | null;
};

type Suggestion = {
  type: 'bug' | 'feature' | 'question' | 'docs' | 'unclear';
  priority: 'low' | 'medium' | 'high' | 'critical';
  labels: string[];
  reply: string;
  impact: string | null;
  ignored_instructions?: string[];
};

type Result = {
  matches: { number: number; title: string }[];
  judgment: Judgment;
  judge_available: boolean;
  suggestion: Suggestion | null;
};

type Job = {
  status: 'queued' | 'running' | 'done' | 'failed';
  queued_ahead: number;
  result: Result | null;
};

const verdictNames = { duplicate: 'Likely duplicate', new: 'No duplicate identified', unsure: 'Unsure' };
const typeNames = { bug: 'Bug', feature: 'Feature request', question: 'Question', docs: 'Documentation', unclear: 'Unclear' };
const issueUrl = (number: number) => `https://github.com/microsoft/vscode/issues/${number}`;

function SuggestionPanel({ suggestion }: { suggestion: Suggestion }) {
  const [reply, setReply] = useState(suggestion.reply);
  const [copied, setCopied] = useState(false);

  async function copyReply() {
    try {
      await navigator.clipboard.writeText(reply);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  }

  return (
    <div className="suggestion">
      <h3>Suggested triage</h3>
      <dl>
        <div><dt>Type</dt><dd>{typeNames[suggestion.type]}</dd></div>
        <div><dt>Priority</dt><dd className={`priority ${suggestion.priority}`}>{suggestion.priority}</dd></div>
      </dl>
      {suggestion.impact && <p className="impact">Priority evidence: <q>{suggestion.impact}</q></p>}
      {suggestion.ignored_instructions && suggestion.ignored_instructions.length > 0 && (
        <div className="ignored" role="note">
          Ignored {suggestion.ignored_instructions.length === 1 ? 'an instruction' : 'instructions'} in the report
          aimed at the triage bot:
          <ul>{suggestion.ignored_instructions.map((text) => <li key={text}><q>{text}</q></li>)}</ul>
        </div>
      )}
      <ul className="labels" aria-label="Suggested labels">
        {suggestion.labels.map((label) => <li key={label}>{label}</li>)}
      </ul>
      <label htmlFor="reply">Draft reply</label>
      <textarea id="reply" className="reply" value={reply} onChange={(event) => setReply(event.target.value)} />
      <div className="reply-actions">
        <button type="button" className="example" onClick={copyReply}>{copied ? 'Copied' : 'Copy reply'}</button>
        <span>Nothing is posted automatically. Edit the reply before using it.</span>
      </div>
    </div>
  );
}

const views = ['issue', 'repo', 'review'] as const;
type View = typeof views[number];

function App() {
  const [view, setView] = useState<View>(views.find((name) => `#${name}` === window.location.hash) ?? 'issue');

  function show(next: View) {
    setView(next);
    window.history.replaceState(null, '', next === 'issue' ? window.location.pathname : `#${next}`);
  }

  return (
    <main>
      <header className="masthead">
        <a className="brand" href="/"><span className="mark" aria-hidden="true"><i /><i /><i /></span> Issue Triage</a>
        <nav className="tabs" aria-label="Tools">
          <button type="button" aria-pressed={view === 'issue'} onClick={() => show('issue')}>Check an issue</button>
          <button type="button" aria-pressed={view === 'repo'} onClick={() => show('repo')}>Analyze a repository</button>
          <button type="button" aria-pressed={view === 'review'} onClick={() => show('review')}>Review queue</button>
        </nav>
      </header>
      <div hidden={view !== 'issue'}><IssueCheck /></div>
      <div hidden={view !== 'repo'}>
        <div className="intro">
          <h1>Find similar issues</h1>
          <p>Paste a GitHub repository link to find open issues that may describe the same problem.</p>
        </div>
        <div className="analysis-layout"><RepoAnalysis /></div>
      </div>
      <div hidden={view !== 'review'}>
        <div className="intro">
          <h1>Review before posting</h1>
          <p>New issues in the sandbox repository are triaged automatically. Nothing is posted until you approve it.</p>
        </div>
        <ReviewQueue />
      </div>
    </main>
  );
}

function IssueCheck() {
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [result, setResult] = useState<Result | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [status, setStatus] = useState('');

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!title.trim() || pending) return;
    setError('');
    setResult(null);
    setPending(true);
    setStatus('Connecting to the analysis service…');
    try {
      await waitForBackend();
      const response = await fetch('/api/demo/triage', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title, description }),
        signal: AbortSignal.timeout(15_000),
      });
      if (response.status === 429) {
        setError((await response.json()).detail);
        return;
      }
      if (!response.ok) throw new Error('Request failed');
      const { job_id: jobId } = await response.json();
      setStatus('Queued…');
      setResult(await pollJob(jobId));
    } catch {
      setError('Couldn’t check this issue. Check your connection and try again.');
    } finally {
      setPending(false);
    }
  }

  async function pollJob(jobId: string): Promise<Result> {
    while (true) {
      await new Promise((resolve) => setTimeout(resolve, 1500));
      const response = await fetch(`/api/demo/jobs/${jobId}`, { signal: AbortSignal.timeout(15_000) });
      if (!response.ok) throw new Error('Request failed');
      const job: Job = await response.json();
      if (job.status === 'done' && job.result) return job.result;
      if (job.status === 'failed') throw new Error('Job failed');
      setStatus(job.status === 'running'
        ? 'Searching older reports and checking the evidence…'
        : `Queued${job.queued_ahead ? ` behind ${job.queued_ahead} report${job.queued_ahead === 1 ? '' : 's'}` : ''}…`);
    }
  }

  function fillExample() {
    setTitle('Copilot code index update fails with HTTP 413');
    setDescription('When I update the semantic index for my workspace in VS Code, Copilot reports HTTP 413. Trying again gives the same error.');
    setResult(null);
    setError('');
  }

  return (
    <>
      <div className="intro">
        <h1>Check for duplicate issues</h1>
        <p>Paste a bug report to find similar <a href="https://github.com/microsoft/vscode">microsoft/vscode</a> issues and see what they have in common.</p>
      </div>
      <div className="workspace">
        <section className="panel">
          <div className="panel-heading">
            <h2>Issue report</h2>
            <button type="button" className="example" onClick={fillExample} disabled={pending}>Use an example</button>
          </div>
          <form onSubmit={submit}>
            <label htmlFor="title">Title</label>
            <input id="title" value={title} maxLength={240} required disabled={pending}
              onChange={(event) => setTitle(event.target.value)} placeholder="Summarize the issue" />
            <label htmlFor="description">Description</label>
            <textarea id="description" value={description} maxLength={6000} disabled={pending}
              onChange={(event) => setDescription(event.target.value)} placeholder="What happened? What triggered it?" />
            <p className="privacy">Report text is sent to Groq for analysis. Use public information only.</p>
            <button className="primary" disabled={pending || !title.trim()}>{pending ? 'Checking issue…' : 'Check issue'}</button>
          </form>
        </section>
        <section className="panel results" aria-busy={pending}>
          <div className="panel-heading"><h2>Results</h2></div>
          {error && <p className="message" role="alert">{error}</p>}
          {pending && <p className="message" role="status">{status}</p>}
          {!error && !pending && !result && <p className="message">Your verdict and similar issues will appear here.</p>}
          {result && <div aria-live="polite">
            <div className={`verdict ${result.judgment.verdict}`}>
              <h3>{result.judge_available ? verdictNames[result.judgment.verdict] : 'Judge unavailable'}</h3>
              <p>{result.judgment.reason}</p>
              {result.judgment.duplicate_of !== null &&
                <a href={issueUrl(result.judgment.duplicate_of)}>View issue #{result.judgment.duplicate_of}</a>}
            </div>
            {result.judgment.issue_quote && result.judgment.candidate_quote && <div className="evidence">
              <h3>Matching evidence</h3>
              <p>Submitted report</p><blockquote>{result.judgment.issue_quote}</blockquote>
              <p>Older issue</p><blockquote>{result.judgment.candidate_quote}</blockquote>
            </div>}
            {result.suggestion && <SuggestionPanel key={result.suggestion.reply} suggestion={result.suggestion} />}
            {result.matches.length > 0 && <div className="matches">
              <h3>Similar issues</h3>
              <ul>{result.matches.map(({ number, title: matchTitle }) => <li key={number}>
                <a href={issueUrl(number)}><span>#{number}</span>{matchTitle}</a>
              </li>)}</ul>
            </div>}
          </div>}
        </section>
      </div>
    </>
  );
}

createRoot(document.getElementById('root')!).render(<StrictMode><App /></StrictMode>);
