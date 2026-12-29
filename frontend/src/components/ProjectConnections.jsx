import { useCallback, useEffect, useState } from 'react';
import { api } from '../api';
import { formatDate } from './projectLabels';
import { Field, Status } from './ui';

const RUNNING = ['listing', 'copying'];

function Repositories({ project, act, busy }) {
  const [choices, setChoices] = useState(null); // null = not asked yet
  const [repo, setRepo] = useState('');
  const [branch, setBranch] = useState('');
  const connected = project.connections.github;
  const free = (choices || []).filter((r) => !connected.some((c) => c.repo === r.repo));

  return (
    <>
      <h3 className="cost-section-title">Repositories</h3>
      {connected.map((r) => (
        <div key={r.repo} className="connection-row">
          <span className="member-names">
            <span className="member-name">{r.repo}</span>
            <span className="settings-hint">{r.branch} · {r.private ? 'private' : 'public'} · read-only</span>
          </span>
          <button className="btn" disabled={busy} onClick={() => window.confirm(`Stop using ${r.repo} in this project? Its cached copy is deleted.`)
            && act(() => api.removeRepository(project.id, r.repo), 'Repository removed.')}>Remove</button>
        </div>
      ))}
      {choices === null ? (
        <button className="btn" disabled={busy} onClick={() => act(async () => setChoices(await api.listRepositories()))}>Add a repository</button>
      ) : (
        <>
          <Field label="Repository" hint="Only the ones you add here can be read, and only in this project.">
            <select className="field" value={repo} onChange={(e) => setRepo(e.target.value)}>
              <option value="">{free.length ? 'Choose…' : 'No other repository is available to this connection'}</option>
              {free.map((r) => <option key={r.repo} value={r.repo}>{r.repo}{r.private ? ' (private)' : ''}</option>)}
            </select>
          </Field>
          <Field label="Branch">
            <input className="field" value={branch} autoCapitalize="none" onChange={(e) => setBranch(e.target.value)}
              placeholder={free.find((r) => r.repo === repo)?.default_branch || 'Default branch'} />
          </Field>
          <button className="btn btn-primary" disabled={busy || !repo}
            onClick={() => act(async () => { await api.addRepository(project.id, repo, branch.trim()); setRepo(''); setBranch(''); setChoices(null); }, 'Repository added.')}>
            Add
          </button>
        </>
      )}
    </>
  );
}

function SyncStatus({ sync }) {
  if (!sync) return null;
  const running = RUNNING.includes(sync.state);
  return (
    <div className={`notice ${sync.state === 'failed' ? 'notice-error' : ''}`} role="status">
      {running ? `Copying${sync.total ? ` ${sync.done} of ${sync.total}` : '…'}. You can close the app.`
        : sync.state === 'failed' ? `Stopped: ${sync.error} Start again to continue.`
          : `Finished ${formatDate(sync.started_at, true)}: ${sync.imported} new or changed, ${sync.unchanged} unchanged, ${sync.skipped.length} skipped.`}
      {sync.skipped.length > 0 && (
        <details className="history-details">
          <summary>Skipped ({sync.skipped.length})</summary>
          <ul className="brief-list">{sync.skipped.map((s, i) => <li key={i}>{s.name}: {s.reason}</li>)}</ul>
        </details>
      )}
    </div>
  );
}

function Drive({ project, server, act, busy, onChanged }) {
  const [link, setLink] = useState('');
  const [sync, setSync] = useState(null);
  const connected = project.connections.google_drive;
  const running = RUNNING.includes(sync?.state);

  useEffect(() => {
    api.getDriveSync(project.id).then(setSync).catch(() => {});
  }, [project.id]);
  useEffect(() => {
    if (!running) return undefined;
    const timer = setInterval(() => api.getDriveSync(project.id).then((s) => {
      setSync(s);
      if (!RUNNING.includes(s?.state)) onChanged();
    }).catch(() => {}), 2500);
    return () => clearInterval(timer);
  }, [running, project.id, onChanged]);

  return (
    <>
      <h3 className="cost-section-title">Google Drive</h3>
      {connected.map((d) => (
        <div key={d.id} className="connection-row">
          <span className="member-names">
            <span className="member-name">{d.name}</span>
            <span className="settings-hint">{d.folder ? 'Folder' : 'File'} · read-only</span>
          </span>
          <button className="btn" disabled={busy} onClick={() => window.confirm(`Stop reading “${d.name}”? Copies already imported stay until you delete them.`)
            && act(() => api.removeDrive(project.id, d.id), 'Removed.')}>Remove</button>
        </div>
      ))}
      {connected.length > 0 && (
        <button className="btn" disabled={busy || running} onClick={() => act(async () => setSync(await api.startDriveSync(project.id)))}>
          {running ? 'Copying…' : 'Copy new and changed files'}
        </button>
      )}
      <SyncStatus sync={sync} />
      <Field label="Add a folder or file" hint={`First share it in Google Drive with ${server.share_with} as Viewer, then paste its link.`}>
        <input className="field" value={link} inputMode="url" autoCapitalize="none" placeholder="https://drive.google.com/…"
          onChange={(e) => setLink(e.target.value)} />
      </Field>
      <button className="btn" disabled={busy || link.trim().length < 5}
        onClick={() => act(async () => { await api.addDrive(project.id, link.trim()); setLink(''); }, 'Added. Copy its files to make them searchable.')}>
        Add
      </button>
    </>
  );
}

/** What this project may read outside the app. Always read-only, chosen item by item. */
export default function ProjectConnections({ project, onChanged }) {
  const [server, setServer] = useState(null);
  const [status, setStatus] = useState(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.getConnections().then(setServer).catch((e) => setStatus({ type: 'error', text: e.message }));
  }, []);

  const act = useCallback(async (fn, text) => {
    setBusy(true);
    setStatus(null);
    try {
      await fn();
      if (text) {
        setStatus({ type: 'success', text });
        await onChanged();
      }
    } catch (e) {
      setStatus({ type: 'error', text: e.message });
    } finally {
      setBusy(false);
    }
  }, [onChanged]);

  return (
    <section className="card connections">
      <h2 className="card-title">Connected sources</h2>
      <p className="settings-muted">
        The council can read what you add here and nothing else. It can never change a repository or a Drive file.
      </p>
      {server && !server.github.connected && !server.google_drive.connected && (
        <div className="notice">
          No connection is set up on the server yet. The steps are in the repository under docs/CONNECTIONS.md. Until then
          you can upload files under Documents.
        </div>
      )}
      {server && (server.github.connected || project.connections.github.length > 0) && <Repositories project={project} act={act} busy={busy} />}
      {server && (server.google_drive.connected || project.connections.google_drive.length > 0) && (
        <Drive project={project} server={server.google_drive} act={act} busy={busy} onChanged={onChanged} />
      )}
      <Status status={status} />
    </section>
  );
}
