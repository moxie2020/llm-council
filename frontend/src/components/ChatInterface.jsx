import { useEffect, useRef } from 'react';
import ReactMarkdown from 'react-markdown';
import Stage1 from './Stage1';
import Stage2 from './Stage2';
import Stage3 from './Stage3';
import CostSummary from './CostSummary';
import { formatUsd } from './money';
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

/** The recorded cost for an assistant message: live event first, then saved runs. */
function costFor(msg, conversation) {
  if (msg.cost) return msg.cost;
  const runId = msg.council?.run_id;
  if (!runId) return null;
  return (conversation.costs || []).find((c) => c.run_id === runId) || null;
}

/** Finished runs with no saved answer to attach their cost to. */
function orphanRuns(conversation) {
  const shown = new Set(conversation.messages.map((m) => m.council?.run_id || m.cost?.run_id).filter(Boolean));
  return (conversation.costs || []).filter((c) => c.status !== 'active' && !shown.has(c.run_id));
}

function EstimateLine({ preview, estimating, onShowEstimate }) {
  if (estimating) return <div className="cost-preview">Estimating cost…</div>;
  if (!preview) return null;
  if (preview.blocked) {
    return (
      <div className="cost-preview cost-preview-blocked" role="status">
        {preview.blocked.message}
      </div>
    );
  }
  const l = preview.limits;
  return (
    <div className="cost-preview">
      <span>Up to <strong>{formatUsd(preview.estimate.total_usd)}</strong></span>
      {l && <span>· Today {formatUsd(l.day_spent_usd)} of {formatUsd(l.daily_limit_usd)}</span>}
      {preview.requires_confirmation && <span>· needs confirmation</span>}
      <button type="button" className="link-btn" onClick={onShowEstimate}>Details</button>
    </div>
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
  estimating,
  preview,
  onShowEstimate,
  onRefresh,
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
    // The draft is cleared by App once the server accepts the run
    if (input.trim() && !isLoading && !estimating) {
      onSendMessage(input);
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

                  {msg.error && (
                    <div className="notice notice-error stage-notice">
                      {msg.error}
                      {msg.streamLost && (
                        <>
                          {' '}
                          <button className="link-btn" onClick={onRefresh}>Refresh</button>
                        </>
                      )}
                    </div>
                  )}

                  {msg.skippedCalls?.length > 0 && (
                    <div className="notice notice-warning stage-notice">
                      Not sent because no safe cost bound was left in the reservation:{' '}
                      {msg.skippedCalls.map((c) => `${c.model} (${c.stage})`).join(', ')}
                    </div>
                  )}

                  <CostSummary cost={costFor(msg, conversation)} />
                </div>
              )}
            </div>
          ))
        )}

        {conversation.active_run && !isLoading && (
          <div className="notice notice-warning stage-notice" role="status">
            A council run for this conversation is still in progress on the server.{' '}
            <button className="link-btn" onClick={onRefresh}>Refresh</button>
          </div>
        )}

        {orphanRuns(conversation).map((c) => (
          <div key={c.run_id} className="notice notice-warning stage-notice">
            {c.status === 'interrupted'
              ? 'A council run was interrupted (server restart or cancellation) before it saved an answer.'
              : 'A council run ended without a saved answer.'}{' '}
            Its spending is recorded; calls with an unknown outcome are counted at their maximum cost.
            <CostSummary cost={c} />
          </div>
        ))}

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
              {sendError.code === 'model_unavailable' && (
                <button className="link-btn" onClick={onOpenSettings}>Open settings</button>
              )}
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
              disabled={isLoading || estimating}
              rows={3}
              enterKeyHint="enter"
            />
            <button
              type="submit"
              className="send-button btn btn-primary"
              disabled={!input.trim() || isLoading || estimating}
            >
              {estimating ? 'Checking…' : 'Send'}
            </button>
          </form>
          <EstimateLine preview={preview} estimating={estimating} onShowEstimate={onShowEstimate} />
        </div>
      )}
    </div>
  );
}
