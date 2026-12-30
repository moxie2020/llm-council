import { useEffect, useRef } from 'react';
import ReactMarkdown from 'react-markdown';
import AssistantMessage from './AssistantMessage';
import CostSummary from './CostSummary';
import QuestionOptions from './QuestionOptions';
import { formatUsd, MODE_LABELS, shortModel } from './money';
import { APPROACH_LABELS, RESOURCE_LABELS } from './questionOptions';
import { api } from '../api';
import './Projects.css';
import './ChatInterface.css';

const short = shortModel;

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
      .flatMap((m) => [m.council?.run_id, ...(m.council?.earlier_runs || []), m.cost?.run_id, ...(m.rounds || []).map((r) => r.run_id)])
      .filter(Boolean)
  );
  return (conversation.costs || []).filter((c) => c.status !== 'active' && !shown.has(c.run_id)
    && c.run_id !== conversation.interrupted?.run_id);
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

/** What would run, why, what it usually costs and what it can cost at most. */
function EstimateLine({ preview, estimating, onShowEstimate, onReuseResearch }) {
  if (estimating) return <div className="cost-preview">Estimating cost…</div>;
  if (!preview) return null;
  const { council, estimate, limits: l, resources, similar_research: similar } = preview;
  const research = council?.research;
  return (
    <div className="cost-preview" role="status">
      {council?.routing && (
        <span className="cost-preview-route">
          <strong>{MODE_LABELS[council.mode]}</strong>
          {council.mode === 'single' && ` · ${shortModel(council.council_models[0])}`}: {council.routing.reason}
        </span>
      )}
      {research?.approach && !research.reused && council.council_models.length > 1 && (
        <span className="cost-preview-route">{APPROACH_LABELS[research.approach]} research: {research.reason}</span>
      )}
      {preview.blocked ? <span className="cost-preview-blocked">{preview.blocked.message}</span> : (
        <>
          <span>Usually about <strong>{formatUsd(estimate.typical_usd)}</strong>, at most <strong>{formatUsd(estimate.total_usd)}</strong></span>
          {resources && <span>· {RESOURCE_LABELS[resources.profile]} budget</span>}
          {l && <span>· Today {formatUsd(l.day_spent_usd)} of {formatUsd(l.daily_limit_usd)}</span>}
          {preview.requires_confirmation && <span>· asks you first</span>}
        </>
      )}
      {estimate && (
        <button type="button" className="link-btn" onClick={onShowEstimate}>{preview.exception && preview.blocked ? 'Options' : 'Details'}</button>
      )}
      {similar && (
        <span className="cost-preview-route">
          You already have research on this from {similar.age_days === 0 ? 'today' : `${similar.age_days} day(s) ago`}
          {similar.stale ? ' (may be out of date)' : ''}.{' '}
          <button type="button" className="link-btn" onClick={() => onReuseResearch(similar)}>Use it instead</button>
        </span>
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
  profile,
  onProfileChange,
  options,
  onOptionsChange,
  settings,
  onRequestRound,
  roundBusy,
  roundError,
  projects = [],
  onMoveConversation,
  onSaveToProject,
  onResume,
  onDiscardResume,
  onInvestigateFurther,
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

  const busy = isLoading || estimating || roundBusy || Boolean(conversation.active_run);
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
            <p>Try “Research this thoroughly”, “Ask Opus whether…”, “Give me the strongest opposing argument” or “Convene the full council”.</p>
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
                  index={index}
                  conversation={conversation}
                  expandAll={expandAll}
                  isLast={index === conversation.messages.length - 1}
                  isLoading={isLoading}
                  onRefresh={onRefresh}
                  onRequestRound={onRequestRound}
                  roundBusy={roundBusy}
                  roundError={roundError}
                  onSave={saveFor(index)}
                  onInvestigateFurther={busy ? null : onInvestigateFurther}
                />
              )}
            </div>
          ))
        )}

        {conversation.consultation && (
          <div className="notice stage-notice">
            Asked by an external assistant: <strong>{conversation.consultation.agent_name}</strong>. Its cost came from
            that assistant’s allowance.
          </div>
        )}

        {conversation.active_run && !isLoading && (
          <div className="notice notice-warning stage-notice" role="status">
            A council run for this conversation is still in progress on the server. This page checks for the result automatically.{' '}
            <button className="link-btn" onClick={onRefresh}>Refresh</button>
          </div>
        )}

        {conversation.interrupted && !isLoading && !conversation.active_run && (
          <div className="notice notice-warning stage-notice" role="status">
            {conversation.interrupted.shown
              ? 'This answer isn’t complete: a step at the end failed.'
              : 'This question was interrupted before it was answered.'}
            {conversation.interrupted.saved.length > 0
              ? ` Kept: ${conversation.interrupted.saved.join(', ')}. Finishing it pays only for the missing steps.`
              : ' No step had finished.'}
            <div className="button-row">
              <button className="btn" onClick={onDiscardResume}>Discard</button>
              <button className="btn btn-primary" onClick={onResume}>Finish it…</button>
            </div>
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

      <div className="composer">
        {sendError && (
          <div className="notice notice-error composer-error" role="alert">
            {sendError.message}{' '}
            {sendError.code === 'model_unavailable' && (
              <button className="link-btn" onClick={onOpenSettings}>Open settings</button>
            )}
          </div>
        )}
        <form className="input-form" onSubmit={handleSubmit}>
          <textarea
            className="message-input"
            placeholder={conversation.messages.length ? 'Ask a follow-up…' : 'Ask anything, in your own words…'}
            aria-label="Your question"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={handleKeyDown}
            disabled={busy}
            rows={conversation.messages.length ? 1 : 3}
            enterKeyHint="enter"
          />
          <button type="submit" className="send-button btn btn-primary" disabled={!input.trim() || busy}>
            {estimating ? 'Checking…' : 'Send'}
          </button>
        </form>
        <QuestionOptions
          mode={runMode}
          onModeChange={onModeChange}
          profile={profile}
          onProfileChange={onProfileChange}
          options={options}
          onChange={onOptionsChange}
          settings={settings}
          activeConfig={activeConfig}
          projectId={conversation.project_id}
          hasHistory={conversation.messages.length > 0}
          disabled={busy}
        />
        <EstimateLine
          preview={preview}
          estimating={estimating}
          onShowEstimate={onShowEstimate}
          onReuseResearch={(r) => {
            onOptionsChange({ researchId: r.id, researchTitle: r.question });
            if (runMode === 'research' || runMode === 'auto') onModeChange('single');
          }}
        />
      </div>
    </div>
  );
}
