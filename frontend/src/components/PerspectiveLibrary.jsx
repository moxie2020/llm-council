import { useState } from 'react';
import { PlusIcon } from './Icons';
import { api } from '../api';

const BLANK = { name: '', instructions: '' };

/**
 * Create, edit and delete perspectives. Saved straight to the library,
 * separately from any council's model selection.
 */
export default function PerspectiveLibrary({ perspectives, onSettingsChange }) {
  const [editing, setEditing] = useState(null); // perspective id | 'new' | null
  const [form, setForm] = useState(BLANK);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState(null);

  const open = (p) => {
    setEditing(p ? p.id : 'new');
    setForm(p ? { name: p.name, instructions: p.instructions } : BLANK);
    setStatus(null);
  };

  const close = () => {
    setEditing(null);
    setForm(BLANK);
  };

  const run = async (fn, success) => {
    setBusy(true);
    setStatus(null);
    try {
      const result = await fn();
      onSettingsChange(await api.getSettings());
      setStatus(typeof success === 'function' ? success(result) : { type: 'success', text: success });
      close();
    } catch (error) {
      setStatus({ type: 'error', text: error.message });
    } finally {
      setBusy(false);
    }
  };

  const save = () =>
    run(
      () =>
        editing === 'new'
          ? api.createPerspective(form)
          : api.updatePerspective(editing, form),
      'Perspective saved. Councils using it pick up the change on their next question.'
    );

  const remove = (p) => {
    if (!window.confirm(`Delete the “${p.name}” perspective? Councils using it will go back to neutral.`)) return;
    run(() => api.deletePerspective(p.id), (result) => (
      result.unassigned_from?.length
        ? { type: 'warning', text: `Deleted. It was removed from: ${result.unassigned_from.join(', ')}.` }
        : { type: 'success', text: 'Perspective deleted.' }
    ));
  };

  const restore = () => {
    if (!window.confirm('Restore the eight built-in perspectives to their original text? Your own perspectives are kept.')) return;
    run(() => api.restorePerspectives(), 'Built-in perspectives restored.');
  };

  const valid = form.name.trim() && form.instructions.trim();

  const editor = (
    <div className="perspective-editor">
      <label className="form-field">
        <span className="form-label">Name</span>
        <input
          className="field"
          maxLength={60}
          value={form.name}
          onChange={(e) => setForm({ ...form, name: e.target.value })}
        />
      </label>
      <label className="form-field">
        <span className="form-label">Instructions</span>
        <textarea
          className="field perspective-text"
          rows={6}
          maxLength={4000}
          value={form.instructions}
          onChange={(e) => setForm({ ...form, instructions: e.target.value })}
        />
      </label>
      <div className="button-row">
        <button className="btn" onClick={close} disabled={busy}>Cancel</button>
        <button className="btn btn-primary" onClick={save} disabled={busy || !valid}>
          {busy ? 'Saving…' : 'Save perspective'}
        </button>
      </div>
    </div>
  );

  return (
    <section className="card">
      <div className="card-title-row">
        <h2 className="card-title">Perspectives</h2>
        <span className="settings-muted">{perspectives.length}</span>
      </div>
      <p className="settings-muted">
        Roles you can give council members. Assign them per member above. Members are still told to follow the
        evidence and never invent sources.
      </p>
      <ul className="perspective-list">
        {perspectives.map((p) => (
          <li key={p.id} className="perspective">
            {editing === p.id ? editor : (
              <>
                <div className="perspective-head">
                  <span className="member-name">{p.name}</span>
                  {p.builtin && <span className="badge badge-info">Built-in</span>}
                </div>
                <p className="perspective-preview">{p.instructions}</p>
                <div className="button-row">
                  <button className="btn" onClick={() => open(p)} disabled={busy}>Edit</button>
                  <button className="btn btn-danger" onClick={() => remove(p)} disabled={busy}>Delete</button>
                </div>
              </>
            )}
          </li>
        ))}
      </ul>
      {editing === 'new' ? editor : (
        <div className="button-row">
          <button className="btn" onClick={() => open(null)} disabled={busy}><PlusIcon /> New perspective</button>
          <button className="btn btn-ghost" onClick={restore} disabled={busy}>Restore built-ins</button>
        </div>
      )}
      {status && <div className={`notice notice-${status.type}`} role="status">{status.text}</div>}
    </section>
  );
}
