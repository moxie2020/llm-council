import Stage1 from './Stage1';
import Stage2 from './Stage2';
import Stage3 from './Stage3';
import CostSummary from './CostSummary';
import { DissentRecord, Rounds } from './Deliberation';
import ProjectSources from './ProjectSources';
import ResearchReport from './ResearchReport';
import RunDetails from './RunDetails';
import Evidence, { LiveLookups } from './Evidence';
import Collapsible from './Collapsible';
import AnswerFeedback from './AnswerFeedback';
import ReactMarkdown from 'react-markdown';
import Further from './Further';
import Marks from './Marks';
import { MODE_LABELS, STAGE_LABELS, baseModel, shortModel } from './money';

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

/** Earlier runs whose finished steps this answer builds on: they were cut off, or ended without a synthesis. */
const earlierCosts = (msg, conversation) => (conversation.costs || []).filter((c) => msg.council?.earlier_runs?.includes(c.run_id));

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

/** A model other than the chairman's argues against the conclusion. Shown beside it, never merged into it. */
function Challenge({ challenge }) {
  if (!challenge) return null;
  return (
    <Collapsible className="challenge" title="Independent challenge" subtitle={`by ${shortModel(challenge.model)}`} defaultOpen={false}>
      {challenge.response && !challenge.error ? (
        <div className="markdown-content"><ReactMarkdown>{challenge.response}</ReactMarkdown></div>
      ) : <div className="notice notice-warning">The challenger did not answer. It was not asked again.</div>}
      <Marks reply={challenge} />
    </Collapsible>
  );
}

const STAGE1_TITLE = {
  single: 'Answer',
  comparison: 'Independent responses',
  brainstorm: 'Ideas, one list per member',
  council: 'Stage 1: Independent Responses',
  extended: 'Stage 1: Independent Responses',
};

export default function AssistantMessage({
  msg, index, conversation, expandAll, isLast, isLoading, onRefresh, onRequestRound, roundBusy, roundError, onSave, onInvestigateFurther,
}) {
  // onSave(part, response, label): offered only for project conversations, once the answer is stored
  const save = onSave && !msg.loading?.stage1 && !msg.loading?.stage3 && !isLoadingLast(isLast, isLoading) ? onSave : null;
  const mode = msg.mode || msg.council?.mode || (msg.loading ? null : 'council');
  const deliberative = mode === 'council' || mode === 'extended';
  const chaired = deliberative || mode === 'brainstorm';
  const reasons = msg.failureReasons || msg.metadata?.failure_reasons || {};
  const unknown = msg.unknownCitations || msg.metadata?.unknown_citations || [];
  const failed = failedMembers(msg);
  const answerOnly = mode === 'single' || mode === 'comparison';
  const further = msg.stage3?.further || (mode === 'single' ? msg.stage1?.[0]?.further : null);

  return (
    <div className="assistant-message">
      <div className="message-label">
        {MODE_LABELS[mode] || 'Choosing the approach…'}
        {msg.council && msg.council.config_name !== MODE_LABELS[mode] && <span className="message-council"> · {msg.council.config_name}</span>}
      </div>

      <ProjectSources context={msg.context} />

      {msg.warning && <div className="notice notice-warning stage-notice">{msg.warning}</div>}

      {failed.length > 0 && (
        <div className="notice notice-warning stage-notice">
          Did not respond (no substitute used):
          {failed.map((m) => (
            <div key={m}><strong>{shortModel(m)}</strong>{reasons[baseModel(m)] && `: ${reasons[baseModel(m)]}`}</div>
          ))}
        </div>
      )}

      <RunDetails council={msg.council} />

      {msg.loading?.research && (
        <>
          <Loading text={msg.loading.research === 'gather' ? 'One model is gathering the sources for everyone…' : 'Investigating…'} />
          <LiveLookups lookups={msg.lookups} />
        </>
      )}
      {msg.research && (
        <ResearchReport record={msg.research} reused={!!msg.council?.research?.reused} defaultOpen={mode === 'research'}
          onSave={save && ((part, r, label) => save(part, r, label))} />
      )}
      {msg.loading?.check && <Loading text="Checking the sources and findings…" />}
      {unknown.length > 0 && (
        <div className="notice notice-error stage-notice">
          The answer cites source labels that were never given to it: {unknown.map((u) => `[${u}]`).join(', ')}. Treat
          those statements as unsupported.
        </div>
      )}

      {msg.loading?.evidence && <Loading text="Getting the sources ready…" />}
      {/* Stage 1: independent answers */}
      {msg.loading?.stage1 && (
        <Loading text={mode === 'single' ? 'Waiting for the answer…' : 'Every member is working on its own answer…'} />
      )}
      {msg.loading?.stage1 && <LiveLookups lookups={msg.lookups} />}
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
          Did not submit a ballot: {msg.failedRankers.map(shortModel).join(', ')}
        </div>
      )}
      {deliberative && msg.stage2?.length > 0 && (
        <>
          <Stage2
            rankings={msg.stage2}
            labelToModel={msg.metadata?.label_to_model}
            votes={msg.metadata?.votes}
            aggregateRankings={msg.metadata?.aggregate_rankings}
            chairman={msg.stage3?.model}
            defaultOpen={expandAll}
          />
          <DissentRecord dissent={msg.metadata?.dissent} defaultOpen={expandAll} />
        </>
      )}

      {/* Stage 3: chairman synthesis */}
      {msg.loading?.stage3 && <Loading text={mode === 'brainstorm' ? 'Collecting the ideas…' : 'Stage 3: chairman synthesis…'} />}
      {chaired && msg.stage3 && (
        <Stage3 title={mode === 'brainstorm' ? 'All ideas together' : undefined} finalResponse={msg.stage3} defaultOpen labelToModel={msg.metadata?.label_to_model} onSave={save && ((r) => save({ type: 'stage3' }, r, 'Chairman synthesis'))} />
      )}

      {msg.loading?.challenge && <Loading text="Another model is challenging the conclusion…" />}
      <Challenge challenge={msg.challenge} />
      {!msg.loading && further && (
        <Further further={further} inProject={Boolean(conversation.project_id)} onInvestigate={isLast && onInvestigateFurther ? () => onInvestigateFurther(further, msg.council?.run_id) : null} />
      )}
      <Evidence evidence={msg.evidence} />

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
          Some steps could not run.
          <ul className="brief-list">
            {msg.skippedCalls.map((c, i) => <li key={i}>{shortModel(c.model)}, {(STAGE_LABELS[c.stage] || c.stage).toLowerCase()}: {c.reason}</li>)}
          </ul>
        </div>
      )}

      <CostSummary cost={costFor(msg, conversation)} />
      {earlierCosts(msg, conversation).map((c) => <CostSummary key={c.run_id} cost={c} label="Earlier part:" />)}

      {!msg.loading && <AnswerFeedback conversationId={conversation.id} index={index} message={msg} />}

      {(mode === 'extended' || mode === 'brainstorm') && (
        <Rounds
          message={msg}
          mode={mode}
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
