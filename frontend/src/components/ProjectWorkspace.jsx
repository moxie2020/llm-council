import { useCallback, useEffect, useRef, useState } from 'react';
import { PlusIcon } from './Icons';
import { api } from '../api';
import { newIdempotencyKey } from '../idempotency';
import ProjectBrief from './ProjectBrief';
import ProjectExplore from './ProjectExplore';
import ProjectIntelligence from './ProjectIntelligence';
import ProjectConnections from './ProjectConnections';
import CostSheet from './CostSheet';
import ResearchLibrary from './ResearchLibrary';
import { ENTRY_LABELS, formatDate, lowerLabel } from './projectLabels';
import './Projects.css';

const TABS = [
  ['overview', 'Overview'],
  ['documents', 'Documents'],
  ['knowledge', 'Knowledge'],
  ['research', 'Research'],
  ['search', 'Explore'],
  ['settings', 'Settings'],
];

const OWNER_KINDS = [
  'decision', 'priority', 'founder_statement', 'question', 'dependency', 'risk', 'opportunity', 'assumption', 'hypothesis', 'parked', 'conflict', 'rejected',
];
const RESOLVABLE = ['question', 'conflict', 'dependency', 'opportunity', 'risk', 'assumption', 'parked', 'priority', 'hypothesis'];
const DETAILS = [
  ['rationale', 'Why'], ['alternatives', 'Alternatives considered'], ['evidence', 'Evidence for'], ['evidence_against', 'Evidence against'], ['reconsider_if', 'Reconsider if'],
];
const KIND_ORDER = [
  'priority', 'decision', 'recommendation', 'conflict', 'question', 'dependency', 'risk', 'opportunity', 'founder_statement', 'assumption', 'hypothesis',
  'parked', 'rejected',
];

function Status({ status }) {
  if (!status) return null;
  return <div className={`notice notice-${status.type}`} role="status">{status.text}</div>;
}

/** Project list with "new project". */
function ProjectList({ projects, onOpen, onCreated }) {
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState(null);

  const create = async () => {
    setBusy(true);
    setStatus(null);
    try {
      const project = await api.createProject({ name: name.trim() });
      setName('');
      setCreating(false);
      onCreated(project);
    } catch (error) {
      setStatus({ type: 'error', text: error.message });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card">
      <div className="card-title-row">
        <h2 className="card-title">Projects</h2>
        <span className="settings-muted">{projects.length}</span>
      </div>
      <p className="settings-muted">
        Each project keeps its own documents, instructions, knowledge register and conversations. Questions asked
        in a project draw on that project only.
      </p>
      {projects.length > 0 && (
        <ul className="project-list">
          {projects.map((p) => (
            <li key={p.id}>
              <button className="project-item" onClick={() => onOpen(p.id)}>
                <span className="member-name">{p.name}</span>
                <span className="settings-hint">
                  {p.conversation_count} conversation{p.conversation_count === 1 ? '' : 's'} · {p.document_count} document
                  {p.document_count === 1 ? '' : 's'} · {p.entry_count} entr{p.entry_count === 1 ? 'y' : 'ies'}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {creating ? (
        <div className="perspective-editor">
          <label className="form-field">
            <span className="form-label">Project name</span>
            <input className="field" maxLength={100} value={name} autoFocus onChange={(e) => setName(e.target.value)} />
          </label>
          <div className="button-row">
            <button className="btn" onClick={() => setCreating(false)} disabled={busy}>Cancel</button>
            <button className="btn btn-primary" onClick={create} disabled={busy || !name.trim()}>
              {busy ? 'Creating…' : 'Create project'}
            </button>
          </div>
        </div>
      ) : (
        <div className="button-row">
          <button className="btn btn-primary" onClick={() => setCreating(true)}><PlusIcon /> New project</button>
        </div>
      )}
      <Status status={status} />
    </section>
  );
}

function Overview({ project, onNewConversation, onOpenConversation }) {
  return (
    <>
      <ProjectBrief project={project} />
      <section className="card">
        <h2 className="card-title">Conversations</h2>
        {project.conversations.length === 0
          ? <p className="settings-muted">No conversations in this project yet.</p>
          : (
            <ul className="project-list">
              {project.conversations.map((c) => (
                <li key={c.id}>
                  <button className="project-item" onClick={() => onOpenConversation(c.id)}>
                    <span className="member-name">{c.title || 'New Conversation'}</span>
                    <span className="settings-hint">{c.message_count} messages · {formatDate(c.created_at)}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        <div className="button-row">
          <button className="btn btn-primary" onClick={onNewConversation}><PlusIcon /> New conversation here</button>
        </div>
      </section>
    </>
  );
}

function ProjectSettings({ project, projects, settings, onChanged, onDeleted }) {
  const [form, setForm] = useState({
    name: project.name, description: project.description || '', instructions: project.instructions || '',
  });
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState(null);
  const dirty = form.name !== project.name || form.description !== (project.description || '')
    || form.instructions !== (project.instructions || '');

  const save = async (changes, message) => {
    setBusy(true);
    setStatus(null);
    try {
      await api.updateProject(project.id, changes);
      await onChanged();
      setStatus({ type: 'success', text: message });
    } catch (error) {
      setStatus({ type: 'error', text: error.message });
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    if (!window.confirm(`Delete the empty project “${project.name}”?`)) return;
    try {
      await api.deleteProject(project.id);
      onDeleted();
    } catch (error) {
      setStatus({ type: 'error', text: error.message });
    }
  };

  const retrieval = project.retrieval || {};
  const history = project.instructions_history || [];

  return (
    <>
      <section className="card">
        <h2 className="card-title">Project instructions</h2>
        <p className="settings-muted">
          Sent with every question in this project, to every model (not to title generation). Each saved version
          is kept.
        </p>
        <label className="form-field">
          <span className="form-label">Name</span>
          <input className="field" maxLength={100} value={form.name}
            onChange={(e) => setForm({ ...form, name: e.target.value })} />
        </label>
        <label className="form-field">
          <span className="form-label">Description</span>
          <input className="field" maxLength={2000} value={form.description}
            onChange={(e) => setForm({ ...form, description: e.target.value })} />
        </label>
        <label className="form-field">
          <span className="form-label">Instructions</span>
          <textarea className="field perspective-text" rows={8} maxLength={20000} value={form.instructions}
            placeholder="e.g. We are a UK haulage firm with 140 drivers. Give figures in GBP."
            onChange={(e) => setForm({ ...form, instructions: e.target.value })} />
        </label>
        <div className="button-row">
          <button className="btn btn-primary" disabled={busy || !dirty || !form.name.trim()}
            onClick={() => save(form, 'Saved. The next question in this project uses the new instructions.')}>
            {busy ? 'Saving…' : 'Save'}
          </button>
        </div>
        {history.length > 1 && (
          <details className="history-details">
            <summary>{history.length} saved versions of the instructions</summary>
            <ol className="history-list">
              {[...history].reverse().map((h) => (
                <li key={h.saved_at}>
                  <span className="settings-hint">{formatDate(h.saved_at, true)}</span>
                  <pre className="verbatim">{h.text || '(empty)'}</pre>
                </li>
              ))}
            </ol>
          </details>
        )}
        <Status status={status} />
      </section>

      <ProjectConnections project={project} onChanged={onChanged} />

      <ProjectIntelligence project={project} projects={projects} settings={settings} onChanged={onChanged} />

      <section className="card">
        <h2 className="card-title">Knowledge retrieval</h2>
        <p className="settings-muted">
          Before each question, this project’s documents, knowledge register and earlier conversations are searched
          locally (no extra service, no extra cost) and the best-matching excerpts are sent with labels. The added
          text is included in the cost estimate.
        </p>
        <label className="toggle">
          <input type="checkbox" checked={retrieval.enabled !== false} disabled={busy}
            onChange={(e) => save({ retrieval: { enabled: e.target.checked } }, 'Retrieval setting saved.')} />
          Search project knowledge for each question
        </label>
        <label className="form-field">
          <span className="form-label">Maximum excerpt text per question</span>
          <select className="field" value={retrieval.max_context_chars || ''} disabled={busy || retrieval.enabled === false}
            onChange={(e) => save({ retrieval: { max_context_chars: Number(e.target.value) || null } }, 'Retrieval setting saved.')}>
            <option value="">Automatic: sized to the question, the models and your limits</option>
            {[4000, 8000, 16000, 30000, 60000, 120000].map((n) => (
              <option key={n} value={n}>{n.toLocaleString()} characters (about {Math.round(n / 4).toLocaleString()} tokens)</option>
            ))}
          </select>
        </label>
      </section>

      <section className="card">
        <h2 className="card-title">Export</h2>
        <p className="settings-muted">
          Everything in the project: original documents (every version, verbatim), instructions, the knowledge
          register and all conversations.
        </p>
        <div className="button-row">
          <a className="btn" href={api.projectExportUrl(project.id, 'json')} download>Export JSON</a>
          <a className="btn" href={api.projectExportUrl(project.id, 'markdown')} download>Export Markdown</a>
        </div>
        <button className="btn btn-ghost" onClick={remove}>Delete project…</button>
        <p className="settings-hint">Only an empty project can be deleted.</p>
      </section>
    </>
  );
}

const PAGE_LINES = 1000;

function DocumentViewer({ projectId, doc, onClose }) {
  const [version, setVersion] = useState(doc.versions.at(-1).version);
  const [start, setStart] = useState(1);
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let live = true;
    // Large archives are read a window of lines at a time, never whole
    api.getDocument(projectId, doc.id, version, start, PAGE_LINES)
      .then((d) => live && setData(d))
      .catch((e) => live && setError(e.message));
    return () => { live = false; };
  }, [projectId, doc.id, version, start]);

  const go = (nextVersion, nextStart) => {
    setData(null);
    setError(null);
    setVersion(nextVersion);
    setStart(nextStart);
  };
  const meta = doc.versions.find((v) => v.version === version);
  const lines = data ? data.text.replace(/\n$/, '').split('\n') : [];
  const total = data?.total_lines;
  const pager = data && (start > 1 || data.more) && (
    <div className="doc-pager">
      <button className="btn" disabled={start <= 1} onClick={() => go(version, Math.max(1, start - PAGE_LINES))}>Previous</button>
      <span className="settings-hint">
        Lines {data.start_line.toLocaleString()}–{data.end_line.toLocaleString()}
        {total ? ` of ${total.toLocaleString()}` : ''}
      </span>
      <button className="btn" disabled={!data.more} onClick={() => go(version, data.end_line + 1)}>Next</button>
    </div>
  );
  return (
    <div className="doc-viewer">
      <div className="button-row">
        <button className="btn" onClick={onClose}>Back to documents</button>
        <a className="btn" href={api.documentDownloadUrl(projectId, doc.id, version)} download>Download original</a>
      </div>
      <h3 className="member-name">{doc.filename}</h3>
      {doc.versions.length > 1 && (
        <label className="form-field">
          <span className="form-label">Version</span>
          <select className="field" value={version} onChange={(e) => go(Number(e.target.value), 1)}>
            {[...doc.versions].reverse().map((v) => (
              <option key={v.version} value={v.version}>v{v.version} · imported {formatDate(v.uploaded_at, true)}</option>
            ))}
          </select>
        </label>
      )}
      <p className="settings-hint">
        Imported {formatDate(meta.uploaded_at, true)}
        {meta.source_modified_at && ` · file dated ${formatDate(meta.source_modified_at, true)}`}
        {` · ${meta.size.toLocaleString()} bytes · SHA-256 ${meta.sha256.slice(0, 12)}…`}
        {meta.note && ` · ${meta.note}`}
      </p>
      <p className="settings-hint">Shown exactly as imported, with line numbers for reference.</p>
      {error && <div className="notice notice-error">{error}</div>}
      {data?.truncated_lines?.length > 0 && (
        <div className="notice notice-warning">
          Line {data.truncated_lines.join(', ')} is too long to show in full here. Download the original to see all of it.
        </div>
      )}
      {pager}
      {data ? (
        <ol className="verbatim verbatim-lines" start={data.start_line}>
          {lines.map((line, i) => <li key={data.start_line + i}>{line || '\u00a0'}</li>)}
        </ol>
      ) : !error && <p className="settings-muted">Loading…</p>}
      {pager}
    </div>
  );
}

function Documents({ project, onChanged }) {
  const [status, setStatus] = useState(null);
  const [busy, setBusy] = useState(false);
  const [viewing, setViewing] = useState(null);
  const [filter, setFilter] = useState('');
  const [reading, setReading] = useState(null); // { doc, data, key } while approving a transcription
  const input = useRef(null);

  const askToRead = async (doc) => {
    setStatus(null);
    try {
      const data = await api.estimateTranscription(project.id, doc.id);
      setReading({ doc, data: { ...data, filename: doc.filename }, key: newIdempotencyKey() });
    } catch (error) {
      setStatus({ type: 'error', text: error.message });
    }
  };
  const read = async () => {
    const { doc, data, key } = reading;
    setReading(null);
    setBusy(true);
    setStatus({ type: 'warning', text: `Reading ${doc.filename}…` });
    try {
      await api.transcribe(project.id, doc.id, key, data.estimate.total_usd);
      setStatus({ type: 'success', text: `${doc.filename} can now be searched. It is a machine transcription: check it against the original.` });
    } catch (error) {
      setStatus({ type: 'error', text: error.message });
    }
    setBusy(false);
    await onChanged();
  };

  const upload = async (files) => {
    setBusy(true);
    setStatus(null);
    const results = [];
    let failed = false;
    for (const file of files) {
      try {
        const r = await api.uploadDocument(project.id, file);
        results.push(r.status === 'unchanged'
          ? `${file.name}: identical to the current version, not added again`
          : r.status === 'new_version' ? `${file.name}: saved as version ${r.version}` : `${file.name}: imported`);
      } catch (error) {
        failed = true;
        results.push(`${file.name}: ${error.message}`);
      }
    }
    if (input.current) input.current.value = '';
    setBusy(false);
    setStatus({ type: failed ? 'error' : 'success', text: results.join('\n') });
    await onChanged();
  };

  const collect = async (doc) => {
    const name = window.prompt('Collection for this document (leave empty for none)', doc.collection || '');
    if (name === null) return;
    try {
      await api.setCollection(project.id, doc.id, name.trim());
      await onChanged();
    } catch (error) {
      setStatus({ type: 'error', text: error.message });
    }
  };
  const collections = [...new Set(project.documents.map((d) => d.collection).filter(Boolean))].sort();
  const listed = project.documents.filter((d) => !filter || d.collection === filter);

  const remove = async (doc) => {
    if (!window.confirm(`Delete ${doc.filename} and all ${doc.versions.length} version(s)? Export the project first if you may need it.`)) return;
    try {
      await api.deleteDocument(project.id, doc.id);
      await onChanged();
    } catch (error) {
      setStatus({ type: 'error', text: error.message });
    }
  };

  if (viewing) {
    const doc = project.documents.find((d) => d.id === viewing);
    if (doc) return <section className="card"><DocumentViewer projectId={project.id} doc={doc} onClose={() => setViewing(null)} /></section>;
  }

  return (
    <section className="card">
      <h2 className="card-title">Original documents</h2>
      {reading && <CostSheet data={reading.data} mode="transcribe" busy={busy} onConfirm={read} onCancel={() => setReading(null)} />}
      <p className="settings-muted">
        PDF, Word, Excel, images, Markdown, text, CSV, JSON and source code, stored exactly as uploaded (up to 100 MB each). Uploading a file with the same
        name adds a new version; earlier versions are kept. Nothing is summarised or rewritten.
      </p>
      <label className={`btn btn-primary upload-btn ${busy ? 'disabled' : ''}`}>
        <PlusIcon /> {busy ? 'Importing…' : 'Import files'}
        <input ref={input} type="file" multiple disabled={busy} onChange={(e) => e.target.files.length && upload([...e.target.files])} />
      </label>
      <Status status={status} />
      {collections.length > 0 && (
        <select className="field" aria-label="Collection" value={filter} onChange={(e) => setFilter(e.target.value)}>
          <option value="">All collections</option>
          {collections.map((c) => <option key={c} value={c}>{c}</option>)}
        </select>
      )}
      {project.documents.length === 0 ? <p className="settings-muted">No documents yet.</p> : (
        <ul className="project-list">
          {listed.map((d) => {
            const latest = d.versions.at(-1);
            return (
              <li key={d.id} className="doc-row">
                <button className="project-item" onClick={() => setViewing(d.id)}>
                  <span className="member-name">{d.filename}</span>
                  <span className="settings-hint">
                    v{latest.version} · {formatDate(latest.uploaded_at)}
                    {latest.source_modified_at && ` · file dated ${formatDate(latest.source_modified_at)}`}
                    {d.collection && ` · ${d.collection}`}
                    {latest.origin?.type === 'google_drive' && ' · from Google Drive'}
                  </span>
                  {(latest.text?.error || latest.text?.unread_pages?.length > 0) && (
                    <span className="settings-hint doc-unread">
                      {latest.text.error || `${latest.text.unread_pages.length} page(s) not readable yet`}
                    </span>
                  )}
                </button>
                {(d.kind === 'image' ? !latest.text?.transcripts : latest.text?.unread_pages?.length > 0) && (
                  <button className="btn" disabled={busy} onClick={() => askToRead(d)} aria-label={`Read the pictures in ${d.filename}`}>Read…</button>
                )}
                <button className="btn btn-ghost" onClick={() => collect(d)} aria-label={`Collection for ${d.filename}`}>Folder</button>
                <button className="btn btn-ghost" onClick={() => remove(d)} aria-label={`Delete ${d.filename}`}>Delete</button>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

const BLANK_ENTRY = {
  kind: 'decision', text: '', note: '', based_on: null, owner_confirmed: false, decision_type: 'final', conditions: '',
  delegate: '', supersedes: '', rationale: '', alternatives: '', evidence: '', evidence_against: '', reconsider_if: '',
};

function EntryForm({ initial, basedOnEntry, decisions, onCancel, onSave, busy }) {
  const [form, setForm] = useState(initial);
  const needsConfirm = form.kind === 'decision';
  const valid = form.text.trim() && (!needsConfirm || (form.owner_confirmed
    && (form.decision_type !== 'conditional' || form.conditions.trim())));
  const text = (key, label, props = {}) => (
    <label key={key} className="form-field">
      <span className="form-label">{label}</span>
      <textarea className="field" rows={2} maxLength={4000} value={form[key]} onChange={(e) => setForm({ ...form, [key]: e.target.value })} {...props} />
    </label>
  );
  return (
    <div className="perspective-editor entry-form">
      {basedOnEntry && (
        <div className="entry-basis">
          <span className="settings-hint">Responding to {lowerLabel(basedOnEntry.kind)}:</span>
          <blockquote className="entry-quote">{basedOnEntry.text}</blockquote>
        </div>
      )}
      <label className="form-field">
        <span className="form-label">Type</span>
        <select className="field" value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value, owner_confirmed: false })}>
          {OWNER_KINDS.map((k) => <option key={k} value={k}>{ENTRY_LABELS[k]}</option>)}
        </select>
      </label>
      <label className="form-field">
        <span className="form-label">{form.kind === 'decision' ? 'Your decision, in your words' : 'Text'}</span>
        <textarea className="field perspective-text" rows={4} maxLength={20000} value={form.text}
          onChange={(e) => setForm({ ...form, text: e.target.value })} />
      </label>
      {needsConfirm && (
        <label className="form-field">
          <span className="form-label">Kind of decision</span>
          <select className="field" value={form.decision_type} onChange={(e) => setForm({ ...form, decision_type: e.target.value })}>
            <option value="final">Final</option>
            <option value="conditional">Conditional</option>
            <option value="delegated">Delegated to someone</option>
          </select>
        </label>
      )}
      {needsConfirm && form.decision_type === 'conditional' && text('conditions', 'Depends on')}
      {needsConfirm && form.decision_type === 'delegated' && text('delegate', 'Delegated to', { maxLength: 200, rows: 1 })}
      {needsConfirm && decisions.length > 0 && (
        <label className="form-field">
          <span className="form-label">Replaces an earlier decision</span>
          <select className="field" value={form.supersedes} onChange={(e) => setForm({ ...form, supersedes: e.target.value })}>
            <option value="">No</option>
            {decisions.map((d) => <option key={d.id} value={d.id}>{d.text.slice(0, 80)}</option>)}
          </select>
          <span className="settings-hint">The earlier decision stays on record, marked as superseded.</span>
        </label>
      )}
      <details className="history-details">
        <summary>Reasons, alternatives and notes (optional)</summary>
        {DETAILS.map(([key, label]) => text(key, label))}
        {text('note', 'Note')}
      </details>
      {needsConfirm && (
        <label className="toggle confirm-toggle">
          <input type="checkbox" checked={form.owner_confirmed}
            onChange={(e) => setForm({ ...form, owner_confirmed: e.target.checked })} />
          I confirm this is my decision
        </label>
      )}
      <div className="button-row">
        <button className="btn" onClick={onCancel} disabled={busy}>Cancel</button>
        <button className="btn btn-primary" onClick={() => onSave(form)} disabled={busy || !valid}>
          {busy ? 'Saving…' : `Record ${lowerLabel(form.kind)}`}
        </button>
      </div>
    </div>
  );
}

function EntryCard({ entry, byId, onRespond, onDelete, onNote, onResolve, onReplace, projectId }) {
  const [history, setHistory] = useState(null);
  const linked = entry.supersedes || entry.superseded_by || entry.based_on || entry.followed_by.length > 0;
  const src = entry.source || {};
  const basis = entry.based_on && byId[entry.based_on];
  return (
    <li className={`entry entry-${entry.kind}`}>
      <div className="entry-head">
        <span className={`badge entry-badge entry-badge-${entry.kind}`}>{ENTRY_LABELS[entry.kind]}</span>
        {(entry.kind === 'recommendation' || entry.status !== 'open') && (
          <span className={`badge entry-status-${entry.status}`}>{entry.status}</span>
        )}
        {entry.decision_type && entry.decision_type !== 'final' && <span className="badge badge-warn">{entry.decision_type}</span>}
      </div>
      <blockquote className="entry-quote">{entry.text}</blockquote>
      <p className="settings-hint">
        {entry.author === 'owner' ? 'Recorded by you' : `Quoted verbatim from ${src.label} by ${src.model}`}
        {src.conversation_title && ` in “${src.conversation_title}”`}
        {` · ${formatDate(entry.created_at, true)}`}
        {basis && ` · responds to ${lowerLabel(basis.kind)} “${basis.text.slice(0, 60)}${basis.text.length > 60 ? '…' : ''}”`}
      </p>
      {entry.conditions && <p className="entry-note">Depends on: {entry.conditions}</p>}
      {entry.delegate && <p className="entry-note">Delegated to: {entry.delegate}</p>}
      {DETAILS.filter(([k]) => entry[k]).map(([k, label]) => <p key={k} className="entry-note">{label}: {entry[k]}</p>)}
      {entry.note && <p className="entry-note">Note: {entry.note}</p>}
      {history && (
        <ol className="timeline">
          {history.map((h) => (
            <li key={h.id}>
              <strong>{formatDate(h.created_at)}</strong> {ENTRY_LABELS[h.kind]}{h.status !== 'open' && ` (${h.status})`}: {h.text}
              {h.rationale && <span className="settings-hint">Why: {h.rationale}</span>}
            </li>
          ))}
        </ol>
      )}
      <div className="button-row">
        {entry.author === 'ai' && entry.status === 'open' && (
          <>
            <button className="btn" onClick={() => onRespond(entry, 'decision')}>Decide…</button>
            <button className="btn" onClick={() => onRespond(entry, 'rejected')}>Reject…</button>
          </>
        )}
        {entry.kind === 'decision' && entry.status !== 'superseded' && (
          <button className="btn" onClick={() => onReplace(entry)}>Change…</button>
        )}
        {RESOLVABLE.includes(entry.kind) && (
          <button className="btn" onClick={() => onResolve(entry)}>{entry.status === 'resolved' ? 'Reopen' : 'Mark resolved'}</button>
        )}
        {linked && (
          <button className="btn btn-ghost" onClick={() => (history ? setHistory(null)
            : api.getEntryHistory(projectId, entry.id).then(setHistory).catch(() => {}))}>
            {history ? 'Hide history' : 'How it evolved'}
          </button>
        )}
        <button className="btn btn-ghost" onClick={() => onNote(entry)}>{entry.note ? 'Edit note' : 'Add note'}</button>
        {entry.followed_by.length === 0 && <button className="btn btn-ghost" onClick={() => onDelete(entry)}>Delete</button>}
      </div>
    </li>
  );
}

function Knowledge({ project, onChanged }) {
  const [form, setForm] = useState(null); // { initial, basedOnEntry }
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState(null);
  const [filter, setFilter] = useState('all');
  const byId = Object.fromEntries(project.entries.map((e) => [e.id, e]));

  const act = async (fn, message) => {
    setBusy(true);
    setStatus(null);
    try {
      await fn();
      await onChanged();
      setForm(null);
      if (message) setStatus({ type: 'success', text: message });
    } catch (error) {
      setStatus({ type: 'error', text: error.message });
    } finally {
      setBusy(false);
    }
  };

  const save = (f) => act(
    () => api.addOwnerEntry(project.id, {
      kind: f.kind, text: f.text, note: f.note, based_on: f.based_on || undefined,
      ...Object.fromEntries(DETAILS.filter(([k]) => f[k].trim()).map(([k]) => [k, f[k].trim()])),
      ...(f.kind === 'decision' ? {
        decision_type: f.decision_type, supersedes: f.supersedes || undefined,
        conditions: f.decision_type === 'conditional' ? f.conditions : undefined,
        delegate: f.decision_type === 'delegated' ? f.delegate : undefined,
      } : {}),
      owner_confirmed: f.kind === 'decision' ? f.owner_confirmed : false,
    }),
    `${ENTRY_LABELS[f.kind]} recorded.`
  );

  const respond = (entry, kind) => setForm({
    // The owner writes the decision; the recommendation is shown, not copied in
    initial: { ...BLANK_ENTRY, kind, based_on: entry.id },
    basedOnEntry: entry,
  });

  const replace = (entry) => setForm({ initial: { ...BLANK_ENTRY, supersedes: entry.id }, basedOnEntry: null });
  const resolve = (entry) => act(
    () => api.updateEntry(project.id, entry.id, { resolved: entry.status !== 'resolved' }),
    entry.status === 'resolved' ? 'Reopened.' : 'Marked resolved.');
  const decisions = project.entries.filter((e) => e.kind === 'decision' && e.status !== 'superseded');

  const note = (entry) => {
    const value = window.prompt('Note on this entry', entry.note || '');
    if (value === null) return;
    act(() => api.updateEntry(project.id, entry.id, { note: value }), 'Note saved.');
  };

  const remove = (entry) => {
    if (!window.confirm('Delete this entry?')) return;
    act(() => api.deleteEntry(project.id, entry.id), 'Entry deleted.');
  };

  const shown = project.entries
    .filter((e) => filter === 'all' || e.kind === filter)
    .sort((a, b) => KIND_ORDER.indexOf(a.kind) - KIND_ORDER.indexOf(b.kind) || b.created_at.localeCompare(a.created_at));

  return (
    <section className="card">
      <h2 className="card-title">Knowledge register</h2>
      <p className="settings-muted">
        Owner decisions are recorded only by you, with confirmation. AI output saved here stays an AI
        recommendation, hypothesis or question, quoted word for word; deciding on it creates a separate decision in
        your own words.
      </p>
      {form ? (
        <EntryForm key={form.basedOnEntry?.id || form.initial.supersedes || 'new'} initial={form.initial} basedOnEntry={form.basedOnEntry}
          decisions={decisions}
          busy={busy} onCancel={() => setForm(null)} onSave={save} />
      ) : (
        <div className="button-row">
          <button className="btn btn-primary" onClick={() => setForm({ initial: BLANK_ENTRY })}><PlusIcon /> Record entry</button>
        </div>
      )}
      <Status status={status} />
      <label className="form-field">
        <span className="form-label">Show</span>
        <select className="field" value={filter} onChange={(e) => setFilter(e.target.value)}>
          <option value="all">All entries ({project.entries.length})</option>
          {KIND_ORDER.map((k) => (
            <option key={k} value={k}>{ENTRY_LABELS[k]} ({project.entries.filter((e) => e.kind === k).length})</option>
          ))}
        </select>
      </label>
      {shown.length === 0 ? <p className="settings-muted">Nothing recorded yet. Use “Save to project” on an answer to capture AI output.</p> : (
        <ul className="entry-list">
          {shown.map((e) => (
            <EntryCard key={e.id} entry={e} byId={byId} onRespond={respond} onDelete={remove} onNote={note}
              onResolve={resolve} onReplace={replace} projectId={project.id} />
          ))}
        </ul>
      )}
    </section>
  );
}

function highlight(snippet) {
  return snippet.split(/(⟦[^⟧]*⟧)/).map((part, i) => (
    part.startsWith('⟦') ? <mark key={i}>{part.slice(1, -1)}</mark> : <span key={i}>{part}</span>
  ));
}

function Search({ project, onOpenConversation }) {
  const [q, setQ] = useState('');
  const [types, setTypes] = useState('');
  const [linked, setLinked] = useState(false);
  const [results, setResults] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(null);

  const run = async (e) => {
    e?.preventDefault();
    if (!q.trim()) return;
    setBusy(true);
    setError(null);
    try {
      setResults(await api.searchProject(project.id, q.trim(), { types, linked }));
      setOpen(null);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card">
      <h2 className="card-title">Search this project</h2>
      <p className="settings-muted">Finds exact words and passages with a similar meaning.</p>
      <form className="search-form" onSubmit={run}>
        <input className="field" type="search" enterKeyHint="search" placeholder="Search documents, entries, conversations"
          value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search" />
        <button className="btn btn-primary" type="submit" disabled={busy || !q.trim()}>{busy ? '…' : 'Search'}</button>
      </form>
      <div className="segmented" role="radiogroup" aria-label="Search in">
        {[['', 'All'], ['document', 'Documents'], ['entry', 'Entries'], ['conversation', 'Chats']].map(([v, label]) => (
          <button key={v} type="button" role="radio" aria-checked={types === v} className={types === v ? 'active' : ''}
            onClick={() => setTypes(v)}>{label}</button>
        ))}
      </div>
      {project.linked_projects.length > 0 && (
        <label className="toggle">
          <input type="checkbox" checked={linked} onChange={(e) => setLinked(e.target.checked)} />
          Include linked projects
        </label>
      )}
      {error && <div className="notice notice-error">{error}</div>}
      {results && (results.length === 0 ? <p className="settings-muted">No matches.</p> : (
        <ul className="search-results">
          {results.map((r, i) => (
            <li key={i} className="search-result">
              <span className="entry-head">
                <span className="badge badge-info">{r.label}</span>
                {r.project_id !== project.id && <span className="badge">{r.project_name}</span>}
                {r.matched?.length === 1 && r.matched[0] === 'meaning' && <span className="badge">Similar meaning</span>}
              </span>
              <span className="member-name">{r.title}</span>
              <span className="settings-hint">{r.reference}</span>
              <p className="search-snippet">{highlight(r.snippet)}</p>
              <div className="button-row">
                <button className="btn btn-ghost" onClick={() => setOpen(open === i ? null : i)}>
                  {open === i ? 'Hide passage' : 'Show full passage'}
                </button>
                {r.source_type === 'conversation' && (
                  <button className="btn btn-ghost" onClick={() => onOpenConversation(r.source_id)}>Open conversation</button>
                )}
              </div>
              {open === i && <pre className="verbatim">{r.text}</pre>}
            </li>
          ))}
        </ul>
      ))}
    </section>
  );
}

/** The Projects tab: a list of projects, or one project's workspace. */
export default function ProjectWorkspace({
  projectId, onSelectProject, onProjectsChanged, onNewConversation, onOpenConversation, settings,
}) {
  const [projects, setProjects] = useState(null);
  const [project, setProject] = useState(null);
  const [tab, setTab] = useState('overview');
  const [error, setError] = useState(null);

  const loadList = useCallback(
    () => api.listProjects().then(setProjects).catch((e) => setError(e.message)),
    []
  );

  const loadProject = useCallback(() => {
    if (!projectId) return Promise.resolve();
    return api.getProject(projectId)
      .then((p) => { setProject(p); setError(null); })
      .catch((e) => setError(e.message));
  }, [projectId]);

  useEffect(() => {
    api.listProjects().then(setProjects).catch((e) => setError(e.message));
  }, []);

  useEffect(() => {
    if (!projectId) return undefined;
    let live = true;
    api.getProject(projectId)
      .then((p) => { if (live) { setProject(p); setError(null); } })
      .catch((e) => live && setError(e.message));
    return () => { live = false; };
  }, [projectId]);

  // Only show a loaded project if it is the one selected
  const current = project && project.id === projectId ? project : null;

  const changed = async () => {
    await Promise.all([loadProject(), loadList()]);
    onProjectsChanged?.();
  };

  return (
    <div className="settings">
      <div className="settings-inner">
        {error && <div className="notice notice-error">{error}</div>}
        {!projectId ? (
          projects ? (
            <>
              <ProjectList projects={projects} onOpen={onSelectProject}
                onCreated={(p) => { loadList(); onProjectsChanged?.(); onSelectProject(p.id); }} />
              <ResearchLibrary projectId={null} />
            </>
          ) : <p className="settings-muted">Loading projects…</p>
        ) : !current ? <p className="settings-muted">Loading project…</p> : (
          <>
            <div className="project-header">
              <button className="btn btn-ghost" onClick={() => onSelectProject(null)}>All projects</button>
              <h2 className="project-title">{current.name}</h2>
              {current.description && <p className="settings-muted">{current.description}</p>}
            </div>
            <div className="segmented project-tabs" role="tablist">
              {TABS.map(([key, label]) => (
                <button key={key} role="tab" aria-selected={tab === key} className={tab === key ? 'active' : ''}
                  onClick={() => setTab(key)}>{label}</button>
              ))}
            </div>
            {tab === 'overview' && (
              <Overview project={current} onNewConversation={() => onNewConversation(current.id)}
                onOpenConversation={onOpenConversation} />
            )}
            {tab === 'settings' && (
              <ProjectSettings key={current.id} project={current} projects={projects || []} settings={settings} onChanged={changed}
                onDeleted={() => { onSelectProject(null); loadList(); onProjectsChanged?.(); }} />
            )}
            {tab === 'documents' && <Documents project={current} onChanged={changed} />}
            {tab === 'knowledge' && <Knowledge project={current} onChanged={changed} />}
            {tab === 'research' && <ResearchLibrary projectId={current.id} />}
            {tab === 'search' && (
              <ProjectExplore project={current} search={<Search project={current} onOpenConversation={onOpenConversation} />} />
            )}
          </>
        )}
      </div>
    </div>
  );
}
