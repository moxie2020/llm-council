import { useState } from 'react';
import { api } from '../api';
import { shortModel } from './money';

const AREAS = { research: 'Research', engineering: 'Engineering', strategy: 'Strategy and everything else' };

/** Whether the preferred specialists are earning their place, from the owner's own questions. */
export default function TrackRecord() {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const load = (e) => {
    if (e.currentTarget.open && !data) api.getPerformance().then(setData).catch((x) => setError(x.message));
  };
  return (
    <section className="card">
      <details className="history-details" onToggle={load}>
        <summary>Track record of each model</summary>
        {error && <div className="notice notice-error">{error}</div>}
        {data && <p className="settings-muted">{data.caution} Nothing is changed automatically.</p>}
        {data?.areas.map((a) => (
          <div key={a.area}>
            <h3 className="cost-section-title">{AREAS[a.area]}</h3>
            <p className="settings-hint">{a.note}</p>
            <ul className="cost-rows">
              {a.models.map((m) => (
                <li key={m.model} className="cost-row">
                  <span className="cost-row-main">
                    <span className="cost-row-name">{shortModel(m.model)}{m.preferred && ' · specialist'}</span>
                    <span className="cost-row-sub">
                      {m.asked} asked{m.failed > 0 && ` · ${m.failed} failed`}{m.ranked > 0 && ` · first in ${m.first_places} of ${m.ranked}`}
                      {(m.owner_best + m.owner_helpful + m.owner_unhelpful) > 0
                        && ` · you: best ${m.owner_best}, useful ${m.owner_helpful}, not useful ${m.owner_unhelpful}`}
                    </span>
                  </span>
                  <span className="cost-row-amount">{m.peer_score == null ? '—' : `${Math.round(m.peer_score * 100)}%`}</span>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </details>
    </section>
  );
}
