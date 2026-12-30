import { APPROACH_LABELS, DEPTH_LABELS, EFFORT_LABELS, PROFILE_LABELS, RESOURCE_LABELS } from './questionOptions';
import { formatUsd, shortModel } from './money';

/** Who took part and at which reasoning level, and why this approach was chosen. */
export default function RunDetails({ council }) {
  if (!council?.effort_detail) return null; // answers from before this was recorded
  const rows = Object.entries(council.effort_detail);
  const { auto_profile: auto, research, resources } = council;
  const several = council.council_models.length > 1;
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
        {council.auto_roles && <li className="settings-hint">Roles were chosen automatically from the subject of the question.</li>}
        {resources && (
          <li className="settings-hint">
            Budget: {resources.exception ? 'your one-time approval' : RESOURCE_LABELS[resources.profile].toLowerCase()}, at most{' '}
            {formatUsd(resources.authorised_usd)}. {!resources.exception && resources.reason}
          </li>
        )}
        {research?.approach && !research.reused && several && (
          <li className="settings-hint">Research: {APPROACH_LABELS[research.approach].toLowerCase()}. {research.reason}</li>
        )}
        {(research?.tier || research?.web) && (
          <li className="settings-hint">
            Looked {research.own_sources ? 'through project sources' : 'on the web'}{research.own_sources && research.web && ' and the web'}
            {research.tier && ` (${DEPTH_LABELS[research.tier].toLowerCase()})`}. {research.depth_reason}
          </li>
        )}
        {council.context_size && (
          <li className="settings-hint">
            Up to {council.context_size.chars.toLocaleString()} characters of project material. {council.context_size.reason}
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
