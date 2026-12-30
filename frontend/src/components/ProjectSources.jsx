import Collapsible from './Collapsible';

/** Which project material the models were given for this answer (stored with the answer). */
export default function ProjectSources({ context }) {
  if (!context) return null;
  const sources = context.sources || [];
  const parts = [];
  if (context.instructions) parts.push('instructions');
  if (sources.length) parts.push(`${sources.length} excerpt${sources.length === 1 ? '' : 's'}`);
  return (
    <Collapsible
      className="project-sources"
      title={`Project: ${context.project_name}`}
      subtitle={parts.length ? `Sent: ${parts.join(' + ')}` : 'No project material matched'}
      defaultOpen={false}
    >
      {context.retrieval_error && <div className="notice notice-warning">{context.retrieval_error}</div>}
      <p className="stage-description">
        Models were told that only items labelled “Owner decision” are your decisions, and to cite these labels
        rather than invent sources. Check any citation against the original.
      </p>
      {sources.length > 0 && (
        <ul className="source-list">
          {sources.map((s) => (
            <li key={s.label} className="source-row">
              <span className="source-label">[{s.label}]</span>
              <span className="source-main">
                <span className="source-class">{s.class}</span>
                <span className="member-name">{s.title}</span>
                <span className="settings-hint">{s.reference}</span>
              </span>
            </li>
          ))}
        </ul>
      )}
      {context.left_out > 0 && (
        <p className="settings-hint">
          At least {context.left_out} more matching excerpt{context.left_out === 1 ? '' : 's'} did not fit and {context.left_out === 1 ? 'was' : 'were'} not sent.
        </p>
      )}
      {context.earlier_answers > 0 && (
        <p className="settings-hint">
          Earlier answers to nearly the same question were not sent, so that this is a fresh opinion.
        </p>
      )}
    </Collapsible>
  );
}
