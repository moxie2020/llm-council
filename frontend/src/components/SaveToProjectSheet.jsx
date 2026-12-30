import { useEffect, useState } from 'react';
import { CloseIcon } from './Icons';
import { api } from '../api';
import { AI_ENTRY_KINDS, ENTRY_LABELS, lowerLabel, normalizeWs } from './projectLabels';
import './Projects.css';

const KIND_HELP = {
  recommendation: 'Advice from the model. Stays a recommendation until you record your own decision on it.',
  hypothesis: 'An idea to test. Not verified.',
  question: 'Something still to be answered.',
  assumption: 'Something taken as true for now.',
  conflict: 'Two things that do not fit together.',
  risk: 'Something that could go wrong.',
};

/**
 * Save part of an AI output to the project's knowledge register. The text
 * must stay word for word as the model wrote it: trim it to the passage you
 * want, but don't reword it. It is attributed to its model and can never be
 * saved as a decision.
 */
export default function SaveToProjectSheet({ target, projectId, onClose, onSaved }) {
  const [quote, setQuote] = useState(target.text);
  const [kind, setKind] = useState('recommendation');
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    const onKey = (e) => e.key === 'Escape' && onClose();
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);

  const verbatim = quote.trim() && normalizeWs(target.text).includes(normalizeWs(quote));

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.addAiEntry(projectId, {
        kind, quote: quote.trim(), note, conversation_id: target.conversationId,
        message_index: target.messageIndex, part: target.part,
      });
      onSaved(`Saved as ${lowerLabel(kind)}.`);
    } catch (e) {
      setError(e.message);
      setBusy(false);
    }
  };

  return (
    <div className="sheet-backdrop" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="sheet save-sheet" role="dialog" aria-modal="true" aria-labelledby="save-sheet-title">
        <div className="sheet-header">
          <h2 id="save-sheet-title">Save to project</h2>
          <button className="icon-btn" onClick={onClose} aria-label="Close"><CloseIcon /></button>
        </div>
        <div className="sheet-body">
          <p className="settings-hint">From {target.label} by {target.model}</p>
          <label className="form-field">
            <span className="form-label">Passage (delete what you don’t need; don’t reword)</span>
            <textarea className="field perspective-text" rows={8} value={quote} onChange={(e) => setQuote(e.target.value)} />
          </label>
          {!verbatim && quote.trim() && (
            <div className="notice notice-warning">
              This no longer matches the model’s words. Only trim the text; to write your own view, record an entry
              in the project instead.
            </div>
          )}
          <div className="form-field">
            <span className="form-label">Save as</span>
            <div className="kind-options" role="radiogroup">
              {AI_ENTRY_KINDS.map((k) => (
                <label key={k} className={`kind-option ${kind === k ? 'active' : ''}`}>
                  <input type="radio" name="kind" value={k} checked={kind === k} onChange={() => setKind(k)} />
                  <span>
                    <strong>{ENTRY_LABELS[k]}</strong>
                    <span className="settings-hint">{KIND_HELP[k]}</span>
                  </span>
                </label>
              ))}
            </div>
            <p className="settings-hint">AI output can’t be saved as a decision. Decide on it later in the project’s Knowledge tab.</p>
          </div>
          <label className="form-field">
            <span className="form-label">Note (optional)</span>
            <input className="field" maxLength={4000} value={note} onChange={(e) => setNote(e.target.value)} />
          </label>
          {error && <div className="notice notice-error">{error}</div>}
        </div>
        <div className="save-bar">
          <button className="btn" onClick={onClose} disabled={busy}>Cancel</button>
          <button className="btn btn-primary" onClick={save} disabled={busy || !verbatim}>
            {busy ? 'Saving…' : `Save ${lowerLabel(kind)}`}
          </button>
        </div>
      </div>
    </div>
  );
}
