import { useCallback, useEffect, useState } from 'react';
import { api } from '../api';
import ResearchReport from './ResearchReport';
import { formatDate } from './projectLabels';

/** Stored research of a project (or of no project). Offered for reuse when a similar question is typed. */
export default function ResearchLibrary({ projectId }) {
  const [items, setItems] = useState(null);
  const [open, setOpen] = useState(null);
  const [error, setError] = useState(null);

  const load = useCallback(() => api.listResearch(projectId).then(setItems).catch((e) => setError(e.message)), [projectId]);
  useEffect(() => { load(); }, [load]);

  const show = (id) => api.getResearch(id).then(setOpen).catch((e) => setError(e.message));
  const remove = async (r) => {
    if (!window.confirm('Remove this report from the library? The conversation it came from keeps its copy.')) return;
    try {
      await api.deleteResearch(r.id);
      await load();
    } catch (e) {
      setError(e.message);
    }
  };

  return (
    <section className="card">
      <h2 className="card-title">{projectId ? 'Research' : 'Research outside projects'}</h2>
      {error && <div className="notice notice-error">{error}</div>}
      {open ? (
        <>
          <button className="btn" onClick={() => setOpen(null)}>Back to list</button>
          <p className="member-name">{open.question}</p>
          <ResearchReport record={open} defaultOpen />
        </>
      ) : items?.length ? (
        <ul className="project-list">
          {items.map((r) => (
            <li key={r.id} className="doc-row">
              <button className="project-item" onClick={() => show(r.id)}>
                <span className="member-name">{r.question}</span>
                <span className="settings-hint">
                  {formatDate(r.created_at)} · {r.source_count} source{r.source_count === 1 ? '' : 's'}{r.stale && ' · may be out of date'}
                </span>
              </button>
              <button className="btn btn-ghost" onClick={() => remove(r)}>Delete</button>
            </li>
          ))}
        </ul>
      ) : items && <p className="settings-muted">No research yet. Ask “Research this thoroughly…” to start.</p>}
    </section>
  );
}
