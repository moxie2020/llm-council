import { useEffect, useRef } from 'react';
import ReactMarkdown from 'react-markdown';
import AssistantMessage from './AssistantMessage';
import CostSummary from './CostSummary';
import { formatUsd, MODE_LABELS, MODE_HELP } from './money';
import { api } from '../api';
import './Projects.css';
import './ChatInterface.css';

const short = (model) => model?.split('/')[1] || model;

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

/** Finished runs with no saved answer to attach their cost to. */
function orphanRuns(conversation) {
  const shown = new Set(
    conversation.messages
      .flatMap((m) => [m.council?.run_id, m.cost?.run_id, ...(m.rounds || []).map((r) => r.run_id)])
      .filter(Boolean)
  );
  return (conversation.costs || []).filter((c) => c.status !== 'active' && !shown.has(c.run_id));
}

/** Project membership and exports for the open conversation. */
function ConversationTools({ conversation, projects, onMoveConversation, disabled }) {
  const handleMove = (e) => {
    const value = e.target.value || null;
    const target = projects.find((p) => p.id === value);
    const question = value
      ? `Move this conversation into “${target?.name}”? Later questions here will use that project’s instructions and knowledge.`
      : 'Take this conversation out of its project? Later questions here will not use any project knowledge.';
    if (window.confirm(question)) onMoveConversation(conversation.id, value);
    else e.target.value = conversation.project_id || '';
  };
  return (
    <div className="conversation-tools">
      <select
        className="field"
        aria-label="Project"
        value={conversation.project_id || ''}
        onChange={handleMove}
        disabled={disabled}
      >
        <option value="">No project</option>
        {projects.map((p) => <option key={p.id} value={p.id}>Project: {p.name}</option>)}
      </select>
      {conversation.messages.length > 0 && (
        <>
          <a className="btn" href={api.conversationExportUrl(conversation.id, 'markdown')} download>Export .md</a>
          <a className="btn" href={api.conversationExportUrl(conversation.id, 'json')} download>.json</a>
        </>
      )}
    </div>
  );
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

const MODE_ORDER = ['single', 'comparison', 'council', 'extended'];
const MODE_SHORT = { single: 'Single', comparison: 'Compare', council: 'Council', extended: 'Extended' };

function ModeSelector({ mode, onChange, singleModel, onSingleModelChange, activeConfig, disabled }) {
  const candidates = activeConfig
    ? [...new Set([activeConfig.chairman_model, ...activeConfig.council_models])]
    : [];
  return (
    <div className="mode-selector">
      <div className="segmented mode-segmented" role="radiogroup" aria-label="Mode">
        {MODE_ORDER.map((m) => (
          <button
            key={m}
            type="button"
            role="radio"
            aria-checked={mode === m}
            className={mode === m ? 'active' : ''}
            onClick={() => onChange(m)}
            disabled={disabled}
          >
            {MODE_SHORT[m]}
          </button>
        ))}
      </div>
      <p className="mode-help">
        <strong>{MODE_LABELS[mode]}:</strong> {MODE_HELP[mode]}
      </p>
      {mode === 'single' && candidates.length > 0 && (
        <label className="single-model">
          <span>Model</span>
          <select
            className="field"
            value={singleModel || ''}
            onChange={(e) => onSingleModelChange(e.target.value)}
            disabled={disabled}
          >
            <option value="">{short(activeConfig.chairman_model)} (chairman)</option>
            {candidates.filter((m) => m !== activeConfig.chairman_model).map((m) => (
              <option key={m} value={m}>{short(m)}</option>
            ))}
          </select>
        </label>
      )}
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
  runMode,
  onModeChange,
  singleModel,
  onSingleModelChange,
  onRequestRound,
  roundBusy,
  roundError,
  projects = [],
  onMoveConversation,
  onSaveToProject,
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

  const saveFor = (index) => conversation.project_id && onSaveToProject
    ? (part, response, label) => onSaveToProject({
      conversationId: conversation.id, messageIndex: index, part, text: response.response, model: response.model, label,
    })
    : null;

  return (
    <div className="chat-interface">
      <CouncilBanner activeConfig={activeConfig} onOpenSettings={onOpenSettings} />
      <ConversationTools
        conversation={conversation}
        projects={projects}
        onMoveConversation={onMoveConversation}
        disabled={isLoading || roundBusy}
      />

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
                <AssistantMessage
                  msg={msg}
                  conversation={conversation}
                  expandAll={expandAll}
                  isLast={index === conversation.messages.length - 1}
                  isLoading={isLoading}
                  onRefresh={onRefresh}
                  onRequestRound={onRequestRound}
                  roundBusy={roundBusy}
                  roundError={roundError}
                  onSave={saveFor(index)}
                />
              )}
            </div>
          ))
        )}

        {conversation.active_run && !isLoading && (
          <div className="notice notice-warning stage-notice" role="status">
            A council run for this conversation is still in progress on the server. This page checks for the result automatically.{' '}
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
          <ModeSelector
            mode={runMode}
            onChange={onModeChange}
            singleModel={singleModel}
            onSingleModelChange={onSingleModelChange}
            activeConfig={activeConfig}
            disabled={isLoading || estimating}
          />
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
