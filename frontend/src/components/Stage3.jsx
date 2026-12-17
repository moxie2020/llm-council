import ReactMarkdown from 'react-markdown';
import Collapsible from './Collapsible';
import './Stage3.css';

export default function Stage3({ finalResponse, defaultOpen = true }) {
  if (!finalResponse) {
    return null;
  }

  return (
    <Collapsible
      className="stage3"
      title="Stage 3: Final Council Answer"
      subtitle={`Chairman: ${finalResponse.model.split('/')[1] || finalResponse.model}`}
      defaultOpen={defaultOpen}
    >
      <div className="final-response">
        <div className="chairman-label">
          Chairman: {finalResponse.model.split('/')[1] || finalResponse.model}
        </div>
        <div className="final-text markdown-content">
          <ReactMarkdown>{finalResponse.response}</ReactMarkdown>
        </div>
      </div>
    </Collapsible>
  );
}
