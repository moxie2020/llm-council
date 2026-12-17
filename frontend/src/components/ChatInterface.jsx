import { useEffect, useRef } from 'react';
import ReactMarkdown from 'react-markdown';
import Stage1 from './Stage1';
import Stage2 from './Stage2';
import Stage3 from './Stage3';
import './ChatInterface.css';

const short = (model) => model?.split('/')[1] || model;

/** Council members that did not answer, from live events or the saved record. */
function failedMembers(msg) {
  if (msg.failedModels) return msg.failedModels;
  if (msg.council && msg.stage1) {
    const responded = new Set(msg.stage1.map((r) => r.model));
    return msg.council.council_models.filter((m) => !responded.has(m));
  }
  return [];
}

function CouncilBanner({ activeConfig, onOpenSettings }) {
  if (!activeConfig) return null;
  return (
    <button className="council-banner" onClick={onOpenSettings}>
      <span className="council-banner-name">{activeConfig.name}</span>
      <span className="council-banner-meta">
        {activeConfig.council_models.length} members · chair {short(activeConfig.chairman_model)}
      </span>
      <span className="council-banner-action">Change</span>
    </button>
  );
}

export default function ChatInterface({
  conversation,
  onSendMessage,
  onNewConversation,
  isLoading,
  sendError,
  draft: input,
  onDraftChange: setInput,
  activeConfig,
  uiPrefs,
  onOpenSettings,
}) {
  const messagesEndRef = useRef(null);
  const expandAll = uiPrefs?.expand_stages === 'all';

  const scrollToBottom = () => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  };

  useEffect(() => {
    scrollToBottom();
  }, [conversation]);

  const handleSubmit = (e) => {
    e.preventDefault();
    if (input.trim() && !isLoading) {
      onSendMessage(input);
      setInput('');
    }
  };

  const handleKeyDown = (e) => {
    // Submit on Enter (without Shift) on devices with a physical keyboard.
    // On touch keyboards Enter inserts a new line; use the Send button.
    const coarse = window.matchMedia('(pointer: coarse)').matches;
    if (e.key === 'Enter' && !e.shiftKey && !coarse) {
      e.preventDefault();
      handleSubmit(e);
    }
  };

  if (!conversation) {
    return (
      <div className="chat-interface">
        <CouncilBanner activeConfig={activeConfig} onOpenSettings={onOpenSettings} />
        <div className="empty-state">
          <h2>Welcome to LLM Council</h2>
          <p>Create a new conversation to get started</p>
          <button className="btn btn-primary" onClick={onNewConversation}>
            New conversation
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="chat-interface">
      <CouncilBanner activeConfig={activeConfig} onOpenSettings={onOpenSettings} />

      <div className="messages-container">
        {conversation.messages.length === 0 ? (
          <div className="empty-state">
            <h2>Start a conversation</h2>
            <p>Ask a question to consult the LLM Council</p>
          </div>
        ) : (
          conversation.messages.map((msg, index) => (
            <div key={index} className="message-group">
              {msg.role === 'user' ? (
                <div className="user-message">
                  <div className="message-label">You</div>
                  <div className="message-content">
                    <div className="markdown-content">
                      <ReactMarkdown>{msg.content}</ReactMarkdown>
                    </div>
                  </div>
                </div>
              ) : (
                <div className="assistant-message">
                  <div className="message-label">
                    LLM Council
                    {msg.council && (
                      <span className="message-council"> · {msg.council.config_name}</span>
                    )}
                  </div>

                  {msg.warning && <div className="notice notice-warning stage-notice">{msg.warning}</div>}

                  {failedMembers(msg).length > 0 && (
                    <div className="notice notice-warning stage-notice">
                      Did not respond (no substitute used): {failedMembers(msg).join(', ')}
                    </div>
                  )}

                  {/* Stage 1 */}
                  {msg.loading?.stage1 && (
                    <div className="stage-loading">
                      <div className="spinner"></div>
                      <span>Running Stage 1: Collecting individual responses...</span>
                    </div>
                  )}
                  {msg.stage1 && <Stage1 responses={msg.stage1} defaultOpen={expandAll} />}

                  {/* Stage 2 */}
                  {msg.loading?.stage2 && (
                    <div className="stage-loading">
                      <div className="spinner"></div>
                      <span>Running Stage 2: Peer rankings...</span>
                    </div>
                  )}
                  {msg.failedRankers?.length > 0 && (
                    <div className="notice notice-warning stage-notice">
                      Did not submit a ranking: {msg.failedRankers.join(', ')}
                    </div>
                  )}
                  {msg.stage2 && (
                    <Stage2
                      rankings={msg.stage2}
                      labelToModel={msg.metadata?.label_to_model}
                      aggregateRankings={msg.metadata?.aggregate_rankings}
                      defaultOpen={expandAll}
                    />
                  )}

                  {/* Stage 3 */}
                  {msg.loading?.stage3 && (
                    <div className="stage-loading">
                      <div className="spinner"></div>
                      <span>Running Stage 3: Final synthesis...</span>
                    </div>
                  )}
                  {msg.stage3 && <Stage3 finalResponse={msg.stage3} defaultOpen />}

                  {msg.error && <div className="notice notice-error stage-notice">{msg.error}</div>}
                </div>
              )}
            </div>
          ))
        )}

        {isLoading && (
          <div className="loading-indicator">
            <div className="spinner"></div>
            <span>Consulting the council...</span>
          </div>
        )}

        <div ref={messagesEndRef} />
      </div>

      {conversation.messages.length === 0 && (
        <div className="composer">
          {sendError && (
            <div className="notice notice-error composer-error" role="alert">
              {sendError.message}
              {' '}
              <button className="link-btn" onClick={onOpenSettings}>Open settings</button>
            </div>
          )}
          <form className="input-form" onSubmit={handleSubmit}>
            <textarea
              className="message-input"
              placeholder="Ask your question..."
              aria-label="Your question"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={handleKeyDown}
              disabled={isLoading}
              rows={3}
              enterKeyHint="enter"
            />
            <button
              type="submit"
              className="send-button btn btn-primary"
              disabled={!input.trim() || isLoading}
            >
              Send
            </button>
          </form>
        </div>
      )}
    </div>
  );
}
