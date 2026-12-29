import ReactMarkdown from 'react-markdown';
import Collapsible from './Collapsible';
import { shortModel } from './money';
import './Stage3.css';

/** The chairman's structured synthesis. Advice only: the owner decides. */
export default function Stage3({ finalResponse, defaultOpen = true, title = 'Stage 3: Chairman Synthesis', onSave, labelToModel }) {
  if (!finalResponse) {
    return null;
  }
  const chairman = shortModel(finalResponse.model);
  const missing = finalResponse.missing_sections || [];

  return (
    <Collapsible className="stage3" title={title} subtitle={`Chairman: ${chairman}`} defaultOpen={defaultOpen}>
      <div className="final-response">
        <div className="chairman-label">Chairman: {chairman}</div>
        {missing.length > 0 && !finalResponse.error && (
          <div className="notice notice-warning stage-notice">
            The chairman left out required sections: {missing.join(', ')}. Read the original responses and
            evaluations above for anything that may be missing. It was not asked again.
          </div>
        )}
        {finalResponse.truncated && (
          <div className="notice notice-warning stage-notice">This synthesis reached its length limit and may be cut off.</div>
        )}
        <div className="final-text markdown-content">
          <ReactMarkdown>{finalResponse.response}</ReactMarkdown>
        </div>
        {labelToModel && Object.keys(labelToModel).length > 0 && (
          <div className="identity-key">
            <div className="identity-key-title">Identity key (withheld from the council during deliberation)</div>
            <ul>
              {Object.entries(labelToModel).map(([label, model]) => (
                <li key={label}><strong>{label}</strong>: {model}</li>
              ))}
            </ul>
          </div>
        )}
        <p className="decision-note">
          This is the council’s advice, not a decision. Agreement among models is not proof, and evidence they
          cite may be unverified. You make the final call.
        </p>
        {onSave && !finalResponse.error && (
          <button type="button" className="btn btn-ghost save-link" onClick={() => onSave(finalResponse)}>
            Save to project…
          </button>
        )}
      </div>
    </Collapsible>
  );
}
