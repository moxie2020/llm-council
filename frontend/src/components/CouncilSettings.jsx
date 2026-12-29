import { useCallback, useEffect, useMemo, useState } from 'react';
import ModelPicker from './ModelPicker';
import PerspectiveLibrary from './PerspectiveLibrary';
import BackupsCard from './BackupsCard';
import ExternalAssistants from './ExternalAssistants';
import TrackRecord from './TrackRecord';
import { Specialists, UpdatedCouncilOffer } from './IntelligenceSettings';
import { MODE_LABELS, baseModel } from './money';
import { EFFORT_LABELS, MODES, PROFILES } from './questionOptions';
import { CloseIcon, PlusIcon } from './Icons';
import { formatPrice, formatContext } from './modelFormat';
import { api } from '../api';
import './CouncilSettings.css';

const MAX_MEMBERS = 16;
const NEW_ID = '__new__';
const CHAIRMAN = 'chairman'; // key for the chairman's own calls in the reasoning map

const editable = (config) => ({
  name: config?.name || '',
  council_models: [...(config?.council_models || [])],
  chairman_model: config?.chairman_model || '',
  reasoning: { ...(config?.reasoning || {}) },
  perspectives: { ...(config?.perspectives || {}) },
  profile: config?.profile || null,
});

function ModelStatus({ status }) {
  if (status === 'ok') return <span className="badge badge-ok">Available</span>;
  if (status === 'missing') return <span className="badge badge-bad">Not available</span>;
  return <span className="badge badge-warn">Unverified</span>;
}

function Segmented({ label, value, options, onChange }) {
  return (
    <div className="segmented-wrap">
      <span className="segmented-label">{label}</span>
      <div className="segmented" role="radiogroup" aria-label={label}>
        {options.map(([key, text]) => (
          <button
            key={key}
            role="radio"
            aria-checked={value === key}
            className={value === key ? 'active' : ''}
            onClick={() => onChange(key)}
          >
            {text}
          </button>
        ))}
      </div>
    </div>
  );
}

export default function CouncilSettings({ settings, settingsError, onSettingsChange, onReload, onUiChange, projects, onOpenConversation }) {
  const [catalog, setCatalog] = useState(null);
  const [levels, setLevels] = useState({}); // reasoning levels per configured model
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [editingId, setEditingId] = useState(null);
  const [draft, setDraft] = useState(null);
  const [picker, setPicker] = useState(null); // null | 'member' | 'chairman'
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState(null); // {type, text}
  const [serverMissing, setServerMissing] = useState([]);

  const loadCatalog = useCallback(async (refresh = false) => {
    setCatalogLoading(true);
    try {
      setCatalog(await api.getModels(refresh));
    } catch (error) {
      setCatalog({ models: [], available: false, error: error.message });
    } finally {
      setCatalogLoading(false);
    }
  }, []);

  useEffect(() => {
    loadCatalog();
  }, [loadCatalog]);

  useEffect(() => {
    api.getIntelligence().then((d) => setLevels(d.models)).catch(() => {});
  }, [settings]);

  const configs = useMemo(() => settings?.configs || [], [settings]);
  const activeId = settings?.active_config_id;
  const original = editingId === NEW_ID ? null : configs.find((c) => c.id === editingId) || null;

  // Start by editing the active configuration
  useEffect(() => {
    if (settings && editingId === null) {
      const active = configs.find((c) => c.id === activeId) || configs[0];
      if (active) {
        setEditingId(active.id);
        setDraft(editable(active));
      }
    }
  }, [settings, editingId, configs, activeId]);

  const byId = useMemo(() => {
    const map = {};
    (catalog?.models || []).forEach((m) => {
      map[m.id] = m;
    });
    return map;
  }, [catalog]);

  const statusOf = (id) => {
    if (!catalog?.available) return 'unverified';
    return byId[baseModel(id)] ? 'ok' : 'missing';
  };

  const dirty = draft && JSON.stringify(draft) !== JSON.stringify(editable(original));

  const confirmDiscard = () =>
    !dirty || window.confirm('Discard unsaved changes to this council?');

  const startEditing = (id) => {
    if (!confirmDiscard()) return;
    setEditingId(id);
    setDraft(editable(configs.find((c) => c.id === id)));
    setStatus(null);
    setServerMissing([]);
  };

  const startNew = (copyFrom) => {
    if (!confirmDiscard()) return;
    setEditingId(NEW_ID);
    setDraft(
      copyFrom
        ? { ...editable(copyFrom), name: `${copyFrom.name} (copy)`.slice(0, 60) }
        : { name: 'New council', council_models: [], chairman_model: '', reasoning: {}, perspectives: {}, profile: null }
    );
    setStatus(null);
    setServerMissing([]);
  };

  // ---- Draft edits ------------------------------------------------------
  const update = (patch) => {
    setDraft((d) => ({ ...d, ...patch }));
    setStatus(null);
  };

  const pruneReasoning = (reasoning, members, chairman) =>
    Object.fromEntries(
      Object.entries(reasoning).filter(([id]) => members.includes(id) || id === chairman || id === CHAIRMAN)
    );

  /** The same model can sit more than once: further seats are named model#2, model#3… */
  const addMember = (model) => {
    let id = model;
    for (let n = 2; draft.council_models.includes(id); n += 1) id = `${model}#${n}`;
    const members = [...draft.council_models, id];
    update({ council_models: members, chairman_model: draft.chairman_model || model });
    setPicker(null);
  };

  const removeMember = (id) => {
    const members = draft.council_models.filter((m) => m !== id);
    const perspectives = { ...draft.perspectives };
    delete perspectives[id];
    update({
      council_models: members,
      reasoning: pruneReasoning(draft.reasoning, members, draft.chairman_model),
      perspectives,
    });
  };

  const setChairman = (id) => {
    update({
      chairman_model: id,
      reasoning: pruneReasoning(draft.reasoning, draft.council_models, id),
    });
    setPicker(null);
  };

  const setPerspective = (id, perspectiveId) => {
    const perspectives = { ...draft.perspectives };
    if (perspectiveId) perspectives[id] = perspectiveId;
    else delete perspectives[id];
    update({ perspectives });
  };

  const setEffort = (id, effort) => {
    const reasoning = { ...draft.reasoning };
    if (effort) reasoning[id] = effort;
    else delete reasoning[id];
    update({ reasoning });
  };

  // ---- Validation (server re-checks everything) --------------------------
  const problems = [];
  if (draft) {
    if (!draft.name.trim()) problems.push('Give this council a name.');
    if (draft.council_models.length === 0) problems.push('Add at least one council member.');
    if (!draft.chairman_model) problems.push('Choose a chairman.');
    const missing = [...draft.council_models, draft.chairman_model].filter(
      (id) => id && statusOf(id) === 'missing'
    );
    if (missing.length) {
      problems.push(`Not available on OpenRouter: ${[...new Set(missing)].join(', ')}. Replace or remove them.`);
    }
  }

  // ---- Server actions ----------------------------------------------------
  const run = async (fn) => {
    setBusy(true);
    setStatus(null);
    try {
      await fn();
    } catch (error) {
      setStatus({ type: 'error', text: error.message });
      if (Array.isArray(error.detail?.missing)) setServerMissing(error.detail.missing);
    } finally {
      setBusy(false);
    }
  };

  const save = (andActivate = false) =>
    run(async () => {
      const known = new Set((settings.perspectives || []).map((p) => p.id));
      const perspectives = Object.fromEntries(
        Object.entries(draft.perspectives || {}).filter(([, pid]) => known.has(pid))
      );
      const payload = { ...draft, name: draft.name.trim(), perspectives };
      const result =
        editingId === NEW_ID
          ? await api.createConfig(payload)
          : await api.updateConfig(editingId, payload);
      let next = await api.getSettings();
      if (andActivate) next = await api.activateConfig(result.config.id);
      onSettingsChange(next);
      setEditingId(result.config.id);
      setDraft(editable(result.config));
      setServerMissing([]);
      setStatus(
        result.warning
          ? { type: 'warning', text: result.warning }
          : { type: 'success', text: andActivate ? 'Saved. This council is now active.' : 'Saved.' }
      );
    });

  const activate = () =>
    run(async () => {
      onSettingsChange(await api.activateConfig(editingId));
      setStatus({ type: 'success', text: 'This council is now active for new questions.' });
    });

  const remove = () => {
    if (!window.confirm(`Delete “${original?.name}”? This cannot be undone.`)) return;
    run(async () => {
      const next = await api.deleteConfig(editingId);
      onSettingsChange(next);
      const fallback = next.configs.find((c) => c.id === next.active_config_id) || next.configs[0];
      setEditingId(fallback.id);
      setDraft(editable(fallback));
      setStatus({ type: 'success', text: 'Council deleted.' });
    });
  };

  // ---- Render -------------------------------------------------------------
  if (!settings) {
    return (
      <div className="settings">
        <div className="settings-inner">
          {settingsError ? (
            <div className="notice notice-error">
              Could not load settings: {settingsError}{' '}
              <button className="btn" onClick={onReload}>Retry</button>
            </div>
          ) : (
            <p className="settings-muted">Loading settings…</p>
          )}
        </div>
      </div>
    );
  }

  const isActive = editingId === activeId;
  const canSave = draft && dirty && problems.length === 0 && !busy;
  const ui = settings.ui || {};

  const modelMeta = (id) => {
    const m = byId[baseModel(id)];
    if (!m) return null;
    return (
      <span className="member-meta">
        {formatPrice(m.pricing.prompt)} in · {formatPrice(m.pricing.completion)} out /1M
        {m.context_length ? ` · ${formatContext(m.context_length)} ctx` : ''}
      </span>
    );
  };

  const effortControl = (id) => {
    const model = id === CHAIRMAN ? draft.chairman_model : baseModel(id);
    const known = byId[model];
    const unsupported = catalog?.available && known && !known.supports_reasoning;
    const offered = known?.efforts || levels[model]?.efforts || ['low', 'medium', 'high'];
    const saved = draft.reasoning[id];
    const shown = saved && !offered.includes(saved) ? [...offered, saved] : offered;
    return (
      <label className="effort">
        <span>Reasoning</span>
        <select
          className="field"
          value={draft.reasoning[id] || ''}
          disabled={unsupported}
          onChange={(e) => setEffort(id, e.target.value)}
        >
          {unsupported ? (
            <option value="">Not supported</option>
          ) : (
            <>
              <option value="">{id === CHAIRMAN ? 'Same as the model' : draft.profile ? 'From intelligence level' : 'Model default'}</option>
              {shown.map((e) => <option key={e} value={e}>{EFFORT_LABELS[e] || e}</option>)}
            </>
          )}
        </select>
      </label>
    );
  };

  const perspectiveControl = (id) => (
    <label className="effort">
      <span>Perspective</span>
      <select
        className="field"
        value={draft.perspectives?.[id] || ''}
        onChange={(e) => setPerspective(id, e.target.value)}
      >
        <option value="">None (neutral)</option>
        {(settings.perspectives || []).map((p) => (
          <option key={p.id} value={p.id}>{p.name}</option>
        ))}
      </select>
    </label>
  );

  return (
    <div className="settings">
      <div className="settings-inner">
        <UpdatedCouncilOffer settings={settings} onSettingsChange={onSettingsChange} onUsed={startEditing} />

        {/* ---- Saved councils ---- */}
        <section className="card">
          <h2 className="card-title">Saved councils</h2>
          <label className="visually-hidden" htmlFor="config-select">Council to edit</label>
          <select
            id="config-select"
            className="field"
            value={editingId || ''}
            onChange={(e) => startEditing(e.target.value)}
          >
            {editingId === NEW_ID && <option value={NEW_ID}>New (unsaved)</option>}
            {configs.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}{c.id === activeId ? ' (active)' : ''}
              </option>
            ))}
          </select>
          <div className="button-row">
            <button className="btn" onClick={() => startNew(null)} disabled={busy}>
              <PlusIcon /> New
            </button>
            <button className="btn" onClick={() => startNew({ ...draft })} disabled={busy || !draft}>
              Duplicate
            </button>
            {editingId !== NEW_ID && (
              <button
                className="btn btn-danger"
                onClick={remove}
                disabled={busy || configs.length <= 1}
                title={configs.length <= 1 ? 'The last council cannot be deleted' : undefined}
              >
                Delete
              </button>
            )}
          </div>
          {editingId !== NEW_ID && (
            isActive ? (
              <p className="active-note"><span className="badge badge-ok">Active</span> Used for new questions.</p>
            ) : (
              <button className="btn btn-primary btn-block" onClick={activate} disabled={busy || dirty}>
                {dirty ? 'Save changes before using this council' : 'Use this council'}
              </button>
            )
          )}
        </section>

        {draft && (
          <>
            {/* ---- Name ---- */}
            <section className="card">
              <label className="card-title" htmlFor="config-name">Name</label>
              <input
                id="config-name"
                className="field"
                maxLength={60}
                value={draft.name}
                onChange={(e) => update({ name: e.target.value })}
              />
            </section>

            {/* ---- Intelligence ---- */}
            <section className="card">
              <label className="card-title" htmlFor="config-profile">Intelligence level</label>
              <select id="config-profile" className="field" value={draft.profile || ''}
                onChange={(e) => update({ profile: e.target.value || null })}>
                {PROFILES.map(([v, l]) => <option key={v} value={v}>{v ? l : 'Set per model below'}</option>)}
              </select>
              <p className="settings-hint">
                How hard members think unless you set a level for one below. A question or project can override it.
              </p>
            </section>

            {/* ---- Members ---- */}
            <section className="card">
              <div className="card-title-row">
                <h2 className="card-title">Council members</h2>
                <span className="settings-muted">{draft.council_models.length}/{MAX_MEMBERS}</span>
              </div>
              {catalog && !catalog.available && (
                <div className="notice notice-warning">
                  Model availability can’t be checked right now{catalog.error ? ` (${catalog.error})` : ''}.
                  It will be checked again before each council run.
                </div>
              )}
              {draft.council_models.length === 0 && (
                <p className="settings-muted">No members yet. Add at least one model.</p>
              )}
              <ul className="member-list">
                {draft.council_models.map((id) => {
                  const st = serverMissing.includes(id) ? 'missing' : statusOf(id);
                  return (
                    <li key={id} className={`member ${st === 'missing' ? 'member-missing' : ''}`}>
                      <div className="member-head">
                        <div className="member-names">
                          <span className="member-name">{byId[baseModel(id)]?.name || baseModel(id)}{id.includes('#') && ` (seat ${id.split('#')[1]})`}</span>
                          <span className="member-id mono">{id}</span>
                        </div>
                        <button
                          className="icon-btn"
                          onClick={() => removeMember(id)}
                          aria-label={`Remove ${id}`}
                        >
                          <CloseIcon />
                        </button>
                      </div>
                      <div className="member-badges">
                        <ModelStatus status={st} />
                        {draft.chairman_model === id && <span className="badge badge-info">Chairman</span>}
                        {modelMeta(id)}
                      </div>
                      <div className="member-controls">
                        {perspectiveControl(id)}
                        {effortControl(id)}
                        {!id.includes('#') && draft.chairman_model !== id && (
                          <button className="btn" onClick={() => setChairman(id)}>Make chairman</button>
                        )}
                      </div>
                    </li>
                  );
                })}
              </ul>
              <button
                className="btn btn-block"
                onClick={() => setPicker('member')}
                disabled={draft.council_models.length >= MAX_MEMBERS}
              >
                <PlusIcon /> Add member
              </button>
              <p className="settings-hint">
                A perspective gives a member a role (for example Financial analyst) when it writes its own answer
                and in extended rounds. Peer evaluation stays neutral and anonymous. Add the same model again to give it a
                second seat with another role.
              </p>
            </section>

            {/* ---- Chairman ---- */}
            <section className="card">
              <h2 className="card-title">Chairman</h2>
              <p className="settings-muted">
                Writes the final answer from all responses and rankings. Can be a council member or any other model.
              </p>
              {draft.chairman_model ? (
                <div className="member">
                  <div className="member-head">
                    <div className="member-names">
                      <span className="member-name">{byId[draft.chairman_model]?.name || draft.chairman_model}</span>
                      <span className="member-id mono">{draft.chairman_model}</span>
                    </div>
                  </div>
                  <div className="member-badges">
                    <ModelStatus
                      status={serverMissing.includes(draft.chairman_model) ? 'missing' : statusOf(draft.chairman_model)}
                    />
                    {modelMeta(draft.chairman_model)}
                  </div>
                  <div className="member-controls">{effortControl(CHAIRMAN)}</div>
                </div>
              ) : (
                <p className="settings-muted">No chairman selected.</p>
              )}
              <button className="btn btn-block" onClick={() => setPicker('chairman')}>
                Choose from catalog
              </button>
              <p className="settings-hint">
                The chairman can think harder than the same model does as a member. Only levels a model offers are listed.
              </p>
            </section>

            {status && (
              <div className={`notice notice-${status.type}`} role="status">{status.text}</div>
            )}
            {dirty && problems.length > 0 && (
              <div className="notice notice-error">
                {problems.map((p) => <div key={p}>{p}</div>)}
              </div>
            )}
          </>
        )}

        <Specialists settings={settings} onSettingsChange={onSettingsChange} catalog={catalog}
          catalogLoading={catalogLoading} onRefresh={() => loadCatalog(true)} />

        {/* ---- Perspective library (independent of model choice) ---- */}
        <PerspectiveLibrary perspectives={settings.perspectives || []} onSettingsChange={onSettingsChange} />

        {/* ---- Appearance ---- */}
        <section className="card">
          <h2 className="card-title">Appearance</h2>
          <Segmented
            label="Theme"
            value={ui.theme || 'system'}
            options={[['system', 'System'], ['light', 'Light'], ['dark', 'Dark']]}
            onChange={(theme) => onUiChange({ theme })}
          />
          <label className="form-field">
            <span className="form-label">Default mode for new questions</span>
            <select className="field" value={ui.default_mode || 'auto'} onChange={(e) => onUiChange({ default_mode: e.target.value })}>
              {MODES.map((m) => <option key={m} value={m}>{MODE_LABELS[m]}</option>)}
            </select>
          </label>
          <Segmented
            label="Show stages"
            value={ui.expand_stages || 'final_only'}
            options={[['final_only', 'Final answer only'], ['all', 'All expanded']]}
            onChange={(expand_stages) => onUiChange({ expand_stages })}
          />
        </section>

        <TrackRecord />

        <ExternalAssistants projects={projects} onOpenConversation={onOpenConversation} />

        <BackupsCard />

        <section className="card">
          <h2 className="card-title">Account</h2>
          <form method="post" action="/logout">
            <button type="submit" className="btn btn-block">Sign out</button>
          </form>
        </section>
      </div>

      {draft && dirty && (
        <div className="save-bar">
          <button
            className="btn"
            onClick={() => {
              if (editingId === NEW_ID) {
                const active = configs.find((c) => c.id === activeId) || configs[0];
                setEditingId(active.id);
                setDraft(editable(active));
              } else {
                setDraft(editable(original));
              }
              setStatus(null);
              setServerMissing([]);
            }}
            disabled={busy}
          >
            Discard
          </button>
          {!isActive && (
            <button className="btn" onClick={() => save(true)} disabled={!canSave}>
              Save &amp; use
            </button>
          )}
          <button className="btn btn-primary" onClick={() => save(false)} disabled={!canSave}>
            {busy ? 'Saving…' : 'Save'}
          </button>
        </div>
      )}

      {picker && (
        <ModelPicker
          title={picker === 'member' ? 'Add council member' : 'Choose chairman'}
          catalog={catalog}
          catalogLoading={catalogLoading}
          onRefresh={() => loadCatalog(true)}
          excluded={picker === 'member' ? [] : [draft.chairman_model].filter(Boolean)}
          onSelect={picker === 'member' ? addMember : setChairman}
          onClose={() => setPicker(null)}
        />
      )}
    </div>
  );
}
