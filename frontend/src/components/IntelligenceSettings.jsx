import { useState } from 'react';
import { api } from '../api';
import ModelPicker from './ModelPicker';
import { shortModel } from './money';
import { Status } from './ui';

const SPECIALISTS = [
  ['research', 'Research and knowledge', 'Web research, documents, timelines, competitive intelligence'],
  ['engineering', 'Engineering and analysis', 'Architecture, code, technical evaluation'],
  ['strategy', 'Strategy', 'Business questions and challenges'],
];

/** Preferred model per kind of work. A preference only: any model can be asked anything. */
export function Specialists({ settings, onSettingsChange, catalog, catalogLoading, onRefresh }) {
  const [picking, setPicking] = useState(null);
  const [status, setStatus] = useState(null);

  const choose = async (model) => {
    const area = picking;
    setPicking(null);
    try {
      onSettingsChange(await api.updateSpecialists({ [area]: model }));
      setStatus({ type: 'success', text: 'Saved.' });
    } catch (error) {
      setStatus({ type: 'error', text: error.message });
    }
  };

  return (
    <section className="card">
      <h2 className="card-title">Specialists</h2>
      <p className="settings-muted">
        Who automatic mode turns to first. You can change this per project, or name a model in your question.
      </p>
      {SPECIALISTS.map(([key, label, help]) => (
        <div key={key} className="specialist-row">
          <span className="member-names">
            <span className="form-label">{label}</span>
            <span className="member-name">{shortModel(settings.specialists?.[key])}</span>
            <span className="settings-hint">{help}</span>
          </span>
          <button className="btn" onClick={() => setPicking(key)}>Change</button>
        </div>
      ))}
      <Status status={status} />
      {picking && (
        <ModelPicker title="Choose specialist" catalog={catalog} catalogLoading={catalogLoading} onRefresh={onRefresh}
          excluded={[settings.specialists?.[picking]].filter(Boolean)} onSelect={choose} onClose={() => setPicking(null)} />
      )}
    </section>
  );
}

/** Shown once to installations whose saved councils predate the current models. */
export function UpdatedCouncilOffer({ settings, onSettingsChange, onUsed }) {
  const [error, setError] = useState(null);
  const offer = settings.offer;
  if (!offer) return null;
  const act = async (fn) => {
    try {
      onSettingsChange(await fn());
      return true;
    } catch (e) {
      setError(e.message);
      return false;
    }
  };
  return (
    <section className="card">
      <h2 className="card-title">Newer models are available</h2>
      <p className="settings-muted">
        A council named “Updated council” was added with {offer.models.map(shortModel).join(', ')}, all at high reasoning.
        Your current council is unchanged and stays in use until you switch.
      </p>
      {error && <div className="notice notice-error">{error}</div>}
      <div className="button-row">
        <button className="btn" onClick={() => act(api.dismissOffer)}>Not now</button>
        <button className="btn btn-primary" onClick={async () => {
          if (await act(() => api.activateConfig(offer.config_id))) onUsed(offer.config_id);
        }}>Use updated council</button>
      </div>
    </section>
  );
}
