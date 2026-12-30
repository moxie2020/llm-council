import { useEffect, useState } from 'react';
import { api } from '../api';
import { formatDate } from './projectLabels';

const SECTIONS = [
  ['priorities', 'Approved priorities'],
  ['decisions', 'Your decisions in force'],
  ['awaiting_decision', 'AI recommendations waiting for you'],
  ['questions', 'Open questions'],
  ['dependencies', 'Dependencies'],
  ['risks', 'Risks'],
  ['opportunities', 'Opportunities (not commitments)'],
  ['conflicts', 'Unresolved conflicts'],
  ['assumptions', 'Assumptions and hypotheses (unverified)'],
  ['parked', 'Parked ideas'],
];

function Items({ source, openAll }) {
  return SECTIONS.filter(([k]) => source[k]?.length).map(([k, title]) => (
    <details key={k} className="history-details" open={openAll && ['priorities', 'awaiting_decision'].includes(k)}>
      <summary>{title} ({source[k].length})</summary>
      <ul className="brief-list">
        {source[k].map((e) => (
          <li key={e.id}>
            {e.text}
            <span className="settings-hint">
              {formatDate(e.created_at)}
              {e.decision_type === 'conditional' && ` · depends on: ${e.conditions}`}
              {e.decision_type === 'delegated' && ` · delegated${e.delegate ? ` to ${e.delegate}` : ''}`}
              {e.reconsider_if && ` · reconsider if: ${e.reconsider_if}`}
            </span>
          </li>
        ))}
      </ul>
    </details>
  ));
}

/** The chief of staff's view: what is decided, open and next. Assembled from records, no model involved. */
export default function ProjectBrief({ project }) {
  const [linked, setLinked] = useState(false);
  const [brief, setBrief] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let live = true;
    api.getBrief(project.id, linked).then((b) => live && setBrief(b)).catch((e) => live && setError(e.message));
    return () => { live = false; };
  }, [project.id, linked]);

  const empty = brief && !SECTIONS.some(([k]) => brief[k]?.length);
  return (
    <section className="card">
      <h2 className="card-title">Where things stand</h2>
      {error && <div className="notice notice-error">{error}</div>}
      {brief?.attention.length > 0 && <div className="notice notice-warning">{brief.attention.join('\n')}</div>}
      {empty && (
        <p className="settings-muted">Nothing recorded yet. Decisions, priorities and questions you add under Knowledge appear here.</p>
      )}
      {brief && <Items source={brief} openAll />}
      {brief?.research_gaps.length > 0 && (
        <details className="history-details">
          <summary>Research gaps ({brief.research_gaps.length})</summary>
          <ul className="brief-list">
            {brief.research_gaps.map((g, i) => (
              <li key={i}>{g.text}<span className="settings-hint">{g.source} · {formatDate(g.created_at)}</span></li>
            ))}
          </ul>
        </details>
      )}
      {brief && (brief.relationships.uses.length > 0 || brief.relationships.used_by.length > 0) && (
        <p className="settings-hint">
          {brief.relationships.uses.length > 0 && `Uses material from ${brief.relationships.uses.join(', ')}. `}
          {brief.relationships.used_by.length > 0 && `Its material is used by ${brief.relationships.used_by.join(', ')}.`}
        </p>
      )}
      {brief?.linked.map((b) => (
        <div key={b.project.id}>
          <h3 className="cost-section-title">Linked: {b.project.name}</h3>
          <Items source={b} />
        </div>
      ))}
      {project.linked_projects.length > 0 && (
        <label className="toggle">
          <input type="checkbox" checked={linked} onChange={(e) => setLinked(e.target.checked)} />
          Include linked projects
        </label>
      )}
      <div className="button-row">
        <a className="btn" href={api.briefUrl(project.id, linked)} download>Download brief</a>
      </div>
    </section>
  );
}
