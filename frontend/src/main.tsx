import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { RepoAnalysis } from './RepoAnalysis';
import './style.css';

if (['#issue', '#repo', '#review'].includes(window.location.hash)) {
  window.history.replaceState(null, '', window.location.pathname + window.location.search);
}

function App() {
  return (
    <main>
      <header className="masthead">
        <a className="brand" href="/"><span className="mark" aria-hidden="true"><i /><i /><i /></span> Issue Triage</a>
      </header>
      <div className="intro">
        <h1>Find similar issues</h1>
        <p>Paste a GitHub repository link to find open issues that may describe the same problem.</p>
      </div>
      <div className="analysis-layout"><RepoAnalysis /></div>
    </main>
  );
}

createRoot(document.getElementById('root')!).render(<StrictMode><App /></StrictMode>);
