import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../api';

function when(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

/**
 * Backups: automatic snapshots on the server disk, a full download to keep
 * elsewhere, and restores that are applied at the next restart (the data
 * being replaced is moved aside, never deleted).
 */
export default function BackupsCard() {
  const [info, setInfo] = useState(null);
  const [status, setStatus] = useState(null);
  const [busy, setBusy] = useState(false);
  const fileInput = useRef(null);

  const load = useCallback(async () => {
    try {
      setInfo(await api.getBackups());
    } catch (error) {
      setStatus({ type: 'error', text: error.message });
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const run = async (action, success) => {
    setBusy(true);
    setStatus(null);
    try {
      await action();
      setStatus({ type: 'success', text: success });
      await load();
    } catch (error) {
      setStatus({ type: 'error', text: error.message });
    } finally {
      setBusy(false);
    }
  };

  const restoreSnapshot = (name) => {
    if (!window.confirm(`Restore snapshot ${name} at the next restart? The current data will be moved into a backup folder, not deleted.`)) return;
    run(() => api.queueSnapshotRestore(name), 'Restore queued. Restart the service in the Render dashboard to apply it.');
  };

  const restoreFile = (file) => {
    if (!file) return;
    if (!window.confirm(`Check ${file.name} and restore it at the next restart? The current data will be moved into a backup folder, not deleted.`)) {
      fileInput.current.value = '';
      return;
    }
    run(() => api.queueArchiveRestore(file), 'Backup file verified and queued. Restart the service in the Render dashboard to apply it.')
      .finally(() => { if (fileInput.current) fileInput.current.value = ''; });
  };

  const startup = info?.startup || {};
  return (
    <section className="card">
      <h2 className="card-title">Backups</h2>
      <p className="settings-hint">
        A snapshot is taken automatically before each new app version first runs. Download a full backup
        regularly and keep it somewhere other than this server.
      </p>
      {info && !info.persistent_disk && (
        <div className="notice notice-warning">
          Data is not on a mounted persistent disk. A redeploy would erase it.
        </div>
      )}
      {startup.snapshot_error && (
        <div className="notice notice-error">The last automatic snapshot failed: {startup.snapshot_error}</div>
      )}
      {startup.restored && (
        <div className={`notice ${startup.restored.error ? 'notice-error' : 'notice-success'}`}>
          {startup.restored.error
            ? `The restore failed and your data was left as it was: ${startup.restored.error}`
            : `Data was restored at the last start. The previous data is kept in ${startup.restored.previous_data}.`}
        </div>
      )}
      {info?.pending_restore && (
        <div className="notice notice-warning">
          A restore ({info.pending_restore.type === 'snapshot' ? info.pending_restore.name : 'uploaded file'}) is
          queued for the next restart.{' '}
          <button className="link-btn" disabled={busy} onClick={() => run(() => api.cancelRestore(), 'Restore cancelled.')}>Cancel</button>
        </div>
      )}
      {status && <div className={`notice notice-${status.type}`} role="status">{status.text}</div>}
      <div className="button-row">
        <a className="btn" href={api.backupDownloadUrl()} download>Download full backup</a>
        <button className="btn" disabled={busy} onClick={() => run(() => api.createSnapshot(), 'Snapshot saved on the server.')}>
          Snapshot now
        </button>
      </div>
      <h3 className="form-label">Snapshots on the server (newest first, {info?.keep ?? '…'} automatic kept)</h3>
      {info && info.snapshots.length === 0 && <p className="settings-muted">None yet.</p>}
      <ul className="backup-list">
        {(info?.snapshots || []).map((s) => (
          <li key={s.name} className="backup-item">
            <span>
              {when(s.created_at)}
              <span className="settings-hint"> · {s.reason}</span>
            </span>
            <button className="btn btn-ghost" disabled={busy} onClick={() => restoreSnapshot(s.name)}>Restore…</button>
          </li>
        ))}
      </ul>
      <label className="btn btn-block">
        Restore from a backup file…
        <input
          ref={fileInput}
          type="file"
          accept=".zip,application/zip"
          hidden
          disabled={busy}
          onChange={(e) => restoreFile(e.target.files?.[0])}
        />
      </label>
      <p className="settings-hint">Restores take effect after a restart (Render dashboard → your service → Manual Deploy → Restart service).</p>
    </section>
  );
}
