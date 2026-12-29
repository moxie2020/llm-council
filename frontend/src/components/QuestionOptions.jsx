import { useEffect, useMemo, useState } from 'react';
import { api } from '../api';
import { CloseIcon, PlusIcon } from './Icons';
import { baseModel, shortModel, MODE_LABELS, MODE_HELP } from './money';
import {
  BLANK_OPTIONS, EFFORT_LABELS, INVESTIGATION_OPTIONS, MODES, PROFILES, RESEARCH_OPTIONS, changedCount,
} from './questionOptions';
import './CouncilSettings.css';

const MAX_SEATS = 16;

function Select({ label, hint, value, onChange, children, disabled }) {
  return (
    <label className="form-field">
      <span className="form-label">{label}</span>
      <select className="field" value={value} onChange={(e) => onChange(e.target.value)} disabled={disabled}>{children}</select>
      {hint && <span className="settings-hint">{hint}</span>}
    </label>
  );
}

/** One-off options for this question, in a sheet so the composer stays small. */
function OptionsSheet({ mode, options, onChange, settings, activeConfig, projectId, hasHistory, onClose }) {
  const [levels, setLevels] = useState({});
  const [collections, setCollections] = useState([]);

  useEffect(() => {
    api.getIntelligence().then((d) => setLevels(d.models)).catch(() => {});
    if (projectId) {
      api.getProject(projectId)
        .then((p) => setCollections([...new Set(p.documents.map((d) => d.collection).filter(Boolean))].sort()))
        .catch(() => {});
    }
    const onKey = (e) => e.key === 'Escape' && onClose();
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [projectId, onClose]);

  const models = useMemo(() => {
    const all = (settings?.configs || []).flatMap((c) => [...c.council_models, c.chairman_model]);
    return [...new Set([...all, ...Object.values(settings?.specialists || {})].map(baseModel))].filter(Boolean);
  }, [settings]);
  const roles = settings?.perspectives || [];
  const modelOptions = models.map((m) => <option key={m} value={m}>{shortModel(m)}</option>);
  const roleOptions = roles.map((r) => <option key={r.id} value={r.id}>{r.name}</option>);

  const single = mode === 'single' || mode === 'auto' || mode === 'research';
  const council = !['single', 'research'].includes(mode);
  const chaired = council && mode !== 'comparison';
  const seats = options.committee || [];
  const setSeats = (next) => onChange({ committee: next.length ? next : null });
  const startSeats = () => setSeats((activeConfig?.council_models || []).map((m) => ({
    model: baseModel(m), role: activeConfig.perspectives?.[m] || '',
  })));

  return (
    <div className="sheet-backdrop" onClick={onClose}>
      <div className="sheet" role="dialog" aria-modal="true" aria-label="Options for this question" onClick={(e) => e.stopPropagation()}>
        <div className="sheet-header">
          <h2>Options for this question</h2>
          <button className="icon-btn" onClick={onClose} aria-label="Close"><CloseIcon /></button>
        </div>
        <div className="sheet-scroll">
          <p className="settings-muted">
            All optional, and cleared after sending. You can also just say it: “have Gemini research this”, “ask Opus…”.
          </p>
          <Select label="Web research" value={options.research} onChange={(research) => onChange({ research })}
            disabled={Boolean(options.researchId)}
            hint="Finds current sources before answering. Its cost is part of the estimate.">
            {RESEARCH_OPTIONS.filter(([v]) => mode !== 'research' || !['none', 'each'].includes(v))
              .map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </Select>
          {options.researchId && (
            <div className="notice">
              Using earlier research: “{options.researchTitle}”.{' '}
              <button className="link-btn" onClick={() => onChange({ researchId: null, researchTitle: '', research: '' })}>Remove</button>
            </div>
          )}

          {projectId && mode !== 'research' && (
            <Select label="Look through this project’s sources" value={options.investigation}
              onChange={(investigation) => onChange({ investigation })}
              hint="Each member can search and read documents and connected repositories before answering. Deeper costs more; the estimate includes it.">
              <option value="">Project setting</option>
              {INVESTIGATION_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </Select>
          )}

          {single && (
            <Select label={mode === 'research' ? 'Researcher' : 'Model for a single answer'} value={options.singleModel}
              onChange={(singleModel) => onChange({ singleModel })}>
              <option value="">{mode === 'single' ? 'Chairman' : 'Choose for me'}</option>
              {modelOptions}
            </Select>
          )}
          {(mode === 'single' || mode === 'auto') && (
            <Select label="Answer as" value={options.role} onChange={(role) => onChange({ role })}>
              <option value="">No particular role</option>
              {roleOptions}
            </Select>
          )}
          {chaired && (
            <Select label="Chairman" value={options.chairman} onChange={(chairman) => onChange({ chairman })}>
              <option value="">Council setting ({shortModel(activeConfig?.chairman_model)})</option>
              {modelOptions}
            </Select>
          )}

          {chaired && mode !== 'brainstorm' && (
            <Select label="Independent challenge of the conclusion" value={options.challenge} onChange={(challenge) => onChange({ challenge })}
              hint="Another model looks for what is wrong with the chairman’s recommendation.">
              <option value="">When the stakes justify it</option>
              <option value="yes">Yes</option>
              <option value="no">No</option>
            </Select>
          )}

          {council && (
            <div className="form-field">
              <span className="form-label">Committee</span>
              {seats.length === 0 ? (
                <>
                  <span className="settings-hint">
                    Uses the saved council. Build a one-off committee to give members other roles or use a model more than once.
                  </span>
                  <button className="btn" onClick={startSeats}>Customise committee</button>
                </>
              ) : (
                <>
                  {seats.map((seat, i) => (
                    <div key={i} className="seat-row">
                      <select className="field" aria-label={`Seat ${i + 1} model`} value={seat.model}
                        onChange={(e) => setSeats(seats.map((s, n) => (n === i ? { ...s, model: e.target.value } : s)))}>
                        {modelOptions}
                      </select>
                      <select className="field" aria-label={`Seat ${i + 1} role`} value={seat.role || ''}
                        onChange={(e) => setSeats(seats.map((s, n) => (n === i ? { ...s, role: e.target.value } : s)))}>
                        <option value="">No role</option>
                        {roleOptions}
                      </select>
                      <button className="icon-btn" aria-label={`Remove seat ${i + 1}`}
                        onClick={() => setSeats(seats.filter((_, n) => n !== i))}><CloseIcon /></button>
                    </div>
                  ))}
                  <div className="button-row">
                    <button className="btn" disabled={seats.length >= MAX_SEATS}
                      onClick={() => setSeats([...seats, { model: models[0], role: '' }])}><PlusIcon /> Add seat</button>
                    <button className="btn" onClick={() => setSeats([])}>Use saved council</button>
                  </div>
                  <span className="settings-hint">
                    {seats.length} of {MAX_SEATS} seats, {new Set(seats.map((s) => s.model)).size} different model(s). Each seat costs its own
                    calls. More seats of one model add viewpoints, not independent votes: a ranking needs three different models.
                  </span>
                </>
              )}
            </div>
          )}

          <details className="history-details">
            <summary>Reasoning effort per model</summary>
            {[...models, ...(chaired ? ['chairman'] : [])].map((m) => {
              const known = levels[m]?.efforts;
              const offered = m === 'chairman' ? ['low', 'medium', 'high', 'xhigh', 'max'] : known || [];
              return (
                <Select key={m} label={m === 'chairman' ? 'Chairman’s own calls' : shortModel(m)} value={options.efforts[m] || ''}
                  disabled={known?.length === 0}
                  onChange={(v) => onChange({ efforts: { ...options.efforts, [m]: v } })}>
                  <option value="">{known?.length === 0 ? 'Not adjustable' : 'From intelligence level'}</option>
                  {offered.map((e) => <option key={e} value={e}>{EFFORT_LABELS[e]}</option>)}
                </Select>
              );
            })}
          </details>

          {projectId && (
            <>
              <label className="toggle">
                <input type="checkbox" checked={options.grounded} onChange={(e) => onChange({ grounded: e.target.checked })} />
                Answer only from this project’s material
              </label>
              {collections.length > 0 && (
                <Select label="Collection to draw on" value={options.collection} onChange={(collection) => onChange({ collection })}>
                  <option value="">All documents</option>
                  {collections.map((c) => <option key={c} value={c}>{c}</option>)}
                </Select>
              )}
            </>
          )}
          {hasHistory && (
            <label className="toggle">
              <input type="checkbox" checked={options.includeHistory} onChange={(e) => onChange({ includeHistory: e.target.checked })} />
              Include earlier questions and answers
            </label>
          )}
        </div>
        <div className="sheet-actions">
          <button className="btn" onClick={() => onChange(BLANK_OPTIONS)}>Reset</button>
          <button className="btn btn-primary" onClick={onClose}>Done</button>
        </div>
      </div>
    </div>
  );
}

/** Mode and intelligence are separate choices; everything else is behind "Options". */
export default function QuestionOptions(props) {
  const { mode, onModeChange, profile, onProfileChange, options, disabled } = props;
  const [open, setOpen] = useState(false);
  const count = changedCount(options);
  return (
    <div className="question-options">
      <label>
        <span className="segmented-label">Mode</span>
        <select className="field" value={mode} onChange={(e) => onModeChange(e.target.value)} disabled={disabled}>
          {MODES.map((m) => <option key={m} value={m}>{MODE_LABELS[m]}</option>)}
        </select>
      </label>
      <label>
        <span className="segmented-label">Intelligence</span>
        <select className="field" value={profile} onChange={(e) => onProfileChange(e.target.value)} disabled={disabled}>
          {PROFILES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
      </label>
      <button type="button" className={`btn ${count ? 'btn-selected' : ''}`} onClick={() => setOpen(true)} disabled={disabled}>
        Options{count ? ` (${count})` : ''}
      </button>
      <p className="mode-help">{MODE_HELP[mode]}</p>
      {open && <OptionsSheet {...props} onClose={() => setOpen(false)} />}
    </div>
  );
}
