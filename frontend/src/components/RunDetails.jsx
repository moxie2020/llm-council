import { EFFORT_LABELS, PROFILE_LABELS } from './questionOptions';
import { shortModel } from './money';

/** Who took part and at which reasoning level, and why this approach was chosen. */
export default function RunDetails({ council }) {
  if (!council?.effort_detail) return null; // answers from before this was recorded
  const rows = Object.entries(council.effort_detail);
  const auto = council.auto_profile;
  return (
    <details className="history-details run-details">
      <summary>How this was answered</summary>
      <ul className="cost-rows">
        {council.routing && <li className="settings-hint">Approach chosen automatically: {council.routing.reason}</li>}
        {auto && (
          <li className="settings-hint">
            Reasoning chosen automatically: {PROFILE_LABELS[auto.used]}. {auto.reason}
          </li>
        )}
        {rows.map(([key, d]) => (
          <li key={key} className="cost-row">
            <span className="cost-row-main">
              <span className="cost-row-name">{key === 'chairman' ? `Chairman · ${shortModel(d.model)}` : shortModel(key)}</span>
              <span className="cost-row-sub">{d.note || d.source}</span>
            </span>
            <span className="cost-row-amount">{EFFORT_LABELS[d.effort] || 'Default'}</span>
          </li>
        ))}
        {council.includes_history && <li className="settings-hint">Earlier questions and answers in this conversation were included.</li>}
      </ul>
    </details>
  );
}
