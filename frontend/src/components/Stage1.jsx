import { useState } from 'react';
import ReactMarkdown from 'react-markdown';
import Collapsible from './Collapsible';
import './Stage1.css';

export default function Stage1({ responses, defaultOpen = true }) {
  const [activeTab, setActiveTab] = useState(0);

  if (!responses || responses.length === 0) {
    return null;
  }

  const active = responses[Math.min(activeTab, responses.length - 1)];

  return (
    <Collapsible
      className="stage1"
      title="Stage 1: Individual Responses"
      subtitle={`${responses.length} model${responses.length === 1 ? '' : 's'} responded`}
      defaultOpen={defaultOpen}
    >
      <div className="tabs" role="tablist">
        {responses.map((resp, index) => (
          <button
            key={index}
            role="tab"
            aria-selected={activeTab === index}
            className={`tab ${activeTab === index ? 'active' : ''}`}
            onClick={() => setActiveTab(index)}
          >
            {resp.model.split('/')[1] || resp.model}
          </button>
        ))}
      </div>

      <div className="tab-content" role="tabpanel">
        <div className="model-name">{active.model}</div>
        <div className="response-text markdown-content">
          <ReactMarkdown>{active.response}</ReactMarkdown>
        </div>
      </div>
    </Collapsible>
  );
}
