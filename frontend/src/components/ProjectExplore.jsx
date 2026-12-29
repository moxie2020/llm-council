import { useState } from 'react';
import { api } from '../api';
import { Field, Status } from './ui';

function Timeline({ project }) {
  const [q, setQ] = useState('');
  const [data, setData] = useState(null);
  const [status, setStatus] = useState(null);
  const run = (e) => {
    e.preventDefault();
    api.getChronology(project.id, q.trim()).then((d) => { setData(d); setStatus(null); })
      .catch((err) => setStatus({ type: 'error', text: err.message }));
  };
  return (
    <section className="card">
      <h2 className="card-title">Timeline</h2>
      <p className="settings-muted">Dates written in your documents, plus imports and register entries, oldest first. Ambiguous dates such as 03/04/2020 are left out.</p>
      <form className="search-form" onSubmit={run}>
        <input className="field" type="search" placeholder="Topic (optional)" aria-label="Topic" value={q} onChange={(e) => setQ(e.target.value)} />
        <button className="btn btn-primary" type="submit">Build</button>
      </form>
      <Status status={status} />
      {data && (data.events.length === 0 ? <p className="settings-muted">No dated items found.</p> : (
        <>
          <ol className="timeline">
            {data.events.map((e, i) => (
              <li key={i}>
                <strong>{e.date}</strong> {e.text}
                <span className="settings-hint">
                  {e.title}{e.line ? `, line ${e.line}` : ''}{e.version && e.type === 'mentioned' ? ` (v${e.version})` : ''}
                  {e.status === 'superseded' && ' · superseded'}
                </span>
              </li>
            ))}
          </ol>
          {data.total > data.events.length && <p className="settings-hint">Showing the first {data.events.length} of {data.total}. Add a topic to narrow it.</p>}
        </>
      ))}
    </section>
  );
}

function Compare({ project }) {
  const versions = project.documents.flatMap((d) => d.versions.map((v) => ({
    key: `${d.id}:${v.version}`, label: `${d.filename} v${v.version}`,
  })));
  const [left, setLeft] = useState('');
  const [right, setRight] = useState('');
  const [data, setData] = useState(null);
  const [status, setStatus] = useState(null);
  const side = (key) => ({ id: key.split(':')[0], version: Number(key.split(':')[1]) });
  if (versions.length < 2) return null;
  const run = () => api.compareDocuments(project.id, side(left), side(right))
    .then((d) => { setData(d); setStatus(null); }).catch((e) => setStatus({ type: 'error', text: e.message }));
  const options = [<option key="" value="">Choose…</option>, ...versions.map((v) => <option key={v.key} value={v.key}>{v.label}</option>)];
  return (
    <section className="card">
      <h2 className="card-title">Compare documents</h2>
      <Field label="From"><select className="field" value={left} onChange={(e) => setLeft(e.target.value)}>{options}</select></Field>
      <Field label="To"><select className="field" value={right} onChange={(e) => setRight(e.target.value)}>{options}</select></Field>
      <button className="btn btn-primary" onClick={run} disabled={!left || !right || left === right}>Compare</button>
      <Status status={status} />
      {data && (data.identical ? <p className="settings-muted">The texts are identical.</p> : (
        <>
          <p className="settings-hint">{data.added} line(s) added, {data.removed} removed{data.truncated && ' (cut to the first 2,000 lines)'}</p>
          <pre className="verbatim">
            {data.lines.map((l, i) => (
              <span key={i} className={l[0] === '+' ? 'diff-add' : l[0] === '-' ? 'diff-del' : undefined}>{l}{'\n'}</span>
            ))}
          </pre>
        </>
      ))}
    </section>
  );
}

function Conflicts({ project }) {
  const [data, setData] = useState(null);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState(null);
  const run = () => {
    setBusy(true);
    api.getConflicts(project.id).then(setData).catch((e) => setStatus({ type: 'error', text: e.message })).finally(() => setBusy(false));
  };
  return (
    <section className="card">
      <h2 className="card-title">Possible contradictions</h2>
      <p className="settings-muted">
        Finds statements with similar meaning but different figures, or where only one is negative. These are candidates
        for you to judge; real contradictions can be missed.
      </p>
      <button className="btn btn-primary" onClick={run} disabled={busy}>{busy ? 'Looking…' : 'Look for contradictions'}</button>
      <Status status={status} />
      {data && !data.available && <p className="settings-muted">Search by meaning is not available on this server.</p>}
      {data?.available && data.pairs.length === 0 && <p className="settings-muted">None found.</p>}
      {data?.truncated && <p className="settings-hint">Only the first 1,500 statements were checked.</p>}
      <ul className="search-results">
        {(data?.pairs || []).map((p, i) => (
          <li key={i} className="search-result">
            <span className="badge badge-warn">{p.reasons.join(', ')}</span>
            {[p.left, p.right].map((s, n) => (
              <span key={n} className="source-main">
                <span>{s.text}</span>
                <span className="settings-hint">{s.title}{s.line_start ? `, from line ${s.line_start}` : ''}</span>
              </span>
            ))}
          </li>
        ))}
      </ul>
    </section>
  );
}

export default function ProjectExplore({ project, search }) {
  return (
    <>
      {search}
      <Timeline project={project} />
      <Conflicts project={project} />
      <Compare project={project} />
    </>
  );
}
