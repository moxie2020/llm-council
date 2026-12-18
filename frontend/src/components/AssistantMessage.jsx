import Stage1 from './Stage1';
import Stage2 from './Stage2';
import Stage3 from './Stage3';
import CostSummary from './CostSummary';
import { DissentRecord, Rounds } from './Deliberation';
import ProjectSources from './ProjectSources';
import { MODE_LABELS } from './money';

/** Models that did not answer, from live events or the saved record. */
function failedMembers(msg) {
  if (msg.failedModels) return msg.failedModels;
  if (msg.failed_models) return msg.failed_models;
  if (msg.council && msg.stage1) {
    const responded = new Set(msg.stage1.map((r) => r.model));
    return msg.council.council_models.filter((m) => !responded.has(m));
  }
  return [];
}

/** The recorded cost for an assistant message: live event first, then saved runs. */
function costFor(msg, conversation) {
  if (msg.cost) return msg.cost;
  const runId = msg.council?.run_id;
  if (!runId) return null;
  return (conversation.costs || []).find((c) => c.run_id === runId) || null;
}

/** The last answer is still being written while a run is in progress. */
const isLoadingLast = (isLast, isLoading) => isLast && isLoading;

function Loading({ text }) {
  return (
    <div className="stage-loading">
      <div className="spinner"></div>
      <span>{text}</span>
    </div>
  );
}

const STAGE1_TITLE = {
  single: 'Answer',
  comparison: 'Independent responses',
  council: 'Stage 1: Independent Responses',
  extended: 'Stage 1: Independent Responses',
};

export default function AssistantMessage({
  msg, conversation, expandAll, isLast, isLoading, onRefresh, onRequestRound, roundBusy, roundError, onSave,
}) {
  // onSave(part, response, label): offered only for project conversations, once the answer is stored
  const save = onSave && !msg.loading?.stage1 && !msg.loading?.stage3 && !isLoadingLast(isLast, isLoading) ? onSave : null;
  const mode = msg.mode || msg.council?.mode || 'council';
  const deliberative = mode === 'council' || mode === 'extended';
  const failed = failedMembers(msg);
  const answerOnly = mode === 'single' || mode === 'comparison';

  return (
    <div className="assistant-message">
      <div className="message-label">
        {MODE_LABELS[mode] || 'LLM Council'}
        {msg.council && <span className="message-council"> · {msg.council.config_name}</span>}
      </div>

      <ProjectSources context={msg.context} />

      {msg.warning && <div className="notice notice-warning stage-notice">{msg.warning}</div>}

      {failed.length > 0 && (
        <div className="notice notice-warning stage-notice">
          Did not respond (no substitute used): {failed.join(', ')}
        </div>
      )}

      {/* Stage 1: independent answers */}
      {msg.loading?.stage1 && (
        <Loading text={mode === 'single' ? 'Waiting for the answer…' : 'Collecting independent responses…'} />
      )}
      {msg.stage1 && (
        <Stage1
          responses={msg.stage1}
          title={STAGE1_TITLE[mode]}
          subtitle={mode === 'single' ? msg.stage1[0]?.model : undefined}
          defaultOpen={answerOnly || expandAll}
          onSave={save && ((r) => save({ type: 'stage1', model: r.model }, r, mode === 'single' ? 'Answer' : 'Stage 1 answer'))}
        />
      )}
      {mode === 'comparison' && msg.stage1?.length > 0 && (
        <p className="mode-note">
          Comparison mode: no peer review and no synthesis. The answers above are unedited; weigh them yourself.
        </p>
      )}

      {/* Stage 2: anonymous peer evaluation */}
      {msg.loading?.stage2 && <Loading text="Stage 2: anonymous peer evaluation…" />}
      {msg.failedRankers?.length > 0 && (
        <div className="notice notice-warning stage-notice">
          Did not submit a ranking: {msg.failedRankers.join(', ')}
        </div>
      )}
      {deliberative && msg.stage2?.length > 0 && (
        <>
          <Stage2
            rankings={msg.stage2}
            labelToModel={msg.metadata?.label_to_model}
            aggregateRankings={msg.metadata?.aggregate_rankings}
            defaultOpen={expandAll}
          />
          <DissentRecord dissent={msg.metadata?.dissent} defaultOpen={expandAll} />
        </>
      )}

      {/* Stage 3: chairman synthesis */}
      {msg.loading?.stage3 && <Loading text="Stage 3: chairman synthesis…" />}
      {deliberative && msg.stage3 && (
        <Stage3 finalResponse={msg.stage3} defaultOpen labelToModel={msg.metadata?.label_to_model} onSave={save && ((r) => save({ type: 'stage3' }, r, 'Chairman synthesis'))} />
      )}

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

      {mode === 'extended' && (
        <Rounds
          message={msg}
          costs={conversation.costs}
          onRequestRound={onRequestRound}
          busy={roundBusy || isLoading}
          error={isLast ? roundError : null}
          canRequest={isLast && !isLoading && !!msg.stage3 && !msg.stage3.error && !!msg.council?.run_id}
          onSave={save && !msg.pendingRound ? save : null}
        />
      )}
    </div>
  );
}
