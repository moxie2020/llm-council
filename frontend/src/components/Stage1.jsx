import { useState } from 'react';
import ReactMarkdown from 'react-markdown';
import Collapsible from './Collapsible';
import Citations from './Citations';
import Marks from './Marks';
import { withoutFurther } from './answers';
import { shortModel } from './money';
import './Stage1.css';

const POSITION_TEXT = { changed: 'Position changed', unchanged: 'Position unchanged' };

/**
 * Tabbed view of answers (stage 1, or a round's member responses). The
 * text is shown exactly as the model wrote it.
 */
export default function Stage1({
  responses,
  defaultOpen = true,
  title = 'Stage 1: Individual Responses',
  subtitle,
  className = 'stage1',
  onSave,
}) {
  const [activeTab, setActiveTab] = useState(0);

  if (!responses || responses.length === 0) {
    return null;
  }

  const active = responses[Math.min(activeTab, responses.length - 1)];
  const count = `${responses.length} model${responses.length === 1 ? '' : 's'} responded`;

  return (
    <Collapsible className={className} title={title} subtitle={subtitle || count} defaultOpen={defaultOpen}>
      {responses.length > 1 && (
        <div className="tabs" role="tablist">
          {responses.map((resp, index) => (
            <button
              key={index}
              role="tab"
              aria-selected={activeTab === index}
              className={`tab ${activeTab === index ? 'active' : ''}`}
              onClick={() => setActiveTab(index)}
            >
              {shortModel(resp.model)}
              {resp.perspective && <span className="tab-perspective"> · {resp.perspective.name}</span>}
            </button>
          ))}
        </div>
      )}

      <div className="tab-content" role="tabpanel">
        <div className="model-name">
          {active.model}
          {active.perspective && <span className="perspective-chip">{active.perspective.name}</span>}
          {active.position && (
            <span className={`perspective-chip position-${active.position}`}>{POSITION_TEXT[active.position]}</span>
          )}
        </div>
        <div className="response-text markdown-content">
          <ReactMarkdown>{withoutFurther(active)}</ReactMarkdown>
        </div>
        <Marks reply={active} />
        {active.investigation?.stopped && <div className="notice">Its own lookups ended early: {active.investigation.stopped}.</div>}
        <Citations items={active.citations} />
        {onSave && (
          <button type="button" className="btn btn-ghost save-link" onClick={() => onSave(active)}>
            Save to project…
          </button>
        )}
      </div>
    </Collapsible>
  );
}
