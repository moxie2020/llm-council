import Collapsible from './Collapsible';
import Stage1 from './Stage1';
import Stage3 from './Stage3';
import CostSummary from './CostSummary';
import { ROUND_LABELS, ROUND_HELP, shortModel } from './money';

const short = shortModel;
const MAX_ROUNDS = 4;
const ROUNDS = {
  extended: ['rebuttal', 'cross_examination', 'reconsideration', 'minority'],
  brainstorm: ['develop'],
};

/**
 * How the peer evaluations were spread. Computed by the server from the raw
 * rankings, not written by the chairman, so minority views stay visible.
 */
export function DissentRecord({ dissent, defaultOpen = false }) {
  if (!dissent || !dissent.evaluations) return null;
  const summary = dissent.top_choice_split
    ? 'Evaluators disagreed on the best answer'
    : dissent.unanimous_top
      ? `Everyone who could vote on ${dissent.unanimous_top} ranked it first`
      : `${dissent.evaluations} evaluation${dissent.evaluations === 1 ? '' : 's'}`;
  return (
    <Collapsible className="dissent" title="Dissent record" subtitle={summary} defaultOpen={defaultOpen}>
      <p className="stage-description">
        Taken directly from the peer rankings. Read low-ranked and split answers in Stage 1: a minority view can
        still be right. Unanimity is not proof.
      </p>
      <ul className="dissent-list">
        {dissent.responses.map((r) => (
          <li key={r.model} className="dissent-row">
            <span className="dissent-main">
              <span className="cost-row-name">{r.label}: {short(r.model)}</span>
              {r.perspective && <span className="cost-row-sub">{r.perspective}</span>}
            </span>
            <span className="dissent-stats">
              <span>avg {r.average_rank ?? '—'}</span>
              {r.positions.length > 0 && <span>range {r.best_rank}–{r.worst_rank}</span>}
              <span>1st ×{r.first_place_votes}</span>
              <span>last ×{r.last_place_votes}</span>
            </span>
          </li>
        ))}
      </ul>
    </Collapsible>
  );
}

function positionSummary(round) {
  if (round.kind !== 'reconsideration') return null;
  const changed = round.responses.filter((r) => r.position === 'changed').length;
  const unknown = round.responses.filter((r) => !r.position).length;
  return `${changed} of ${round.responses.length} changed position${unknown ? ` · ${unknown} unstated` : ''}`;
}

/** Extended council: stored rounds, a round in progress, and the actions to request another. */
export function Rounds({ message, mode, costs, onRequestRound, busy, error, canRequest, onSave }) {
  const rounds = message.rounds || [];
  const pending = message.pendingRound;
  const costOf = (runId) => (costs || []).find((c) => c.run_id === runId) || null;
  const remaining = MAX_ROUNDS - rounds.length;
  const kinds = ROUNDS[mode] || [];
  // Suggest the first kind that hasn't been used yet
  const next = kinds.find((k) => !rounds.some((x) => x.kind === k)) || kinds[0];

  return (
    <div className="rounds">
      {rounds.map((round) => (
        <section key={round.run_id || round.number} className="round">
          <div className="round-heading">
            Round {round.number}: {ROUND_LABELS[round.kind]}
            {round.minority && <span className="round-sub"> · {round.minority}</span>}
            {positionSummary(round) && <span className="round-sub"> · {positionSummary(round)}</span>}
          </div>
          {round.failed_models?.length > 0 && (
            <div className="notice notice-warning stage-notice">
              Did not respond (not retried): {round.failed_models.join(', ')}
            </div>
          )}
          <Stage1
            responses={round.responses}
            title={`${ROUND_LABELS[round.kind]} responses`}
            defaultOpen={false}
            className="stage1 round-responses"
            onSave={onSave && ((r) => onSave({ type: 'round_response', model: r.model, round: round.number }, r,
              `Round ${round.number} ${round.kind}`))}
          />
          <Stage3
            finalResponse={round.synthesis}
            title="Updated chairman synthesis"
            defaultOpen
            labelToModel={message.metadata?.label_to_model}
            onSave={onSave && ((r) => onSave({ type: 'round_synthesis', round: round.number }, r, `Round ${round.number} synthesis`))}
          />
          <CostSummary cost={costOf(round.run_id)} />
        </section>
      ))}

      {pending && (
        <div className="stage-loading">
          <div className="spinner"></div>
          <span>
            {pending.responses
              ? 'Members have responded. The chairman is updating the synthesis…'
              : `Running ${ROUND_LABELS[pending.kind]?.toLowerCase()} round: members are responding…`}
          </span>
        </div>
      )}

      {canRequest && !pending && (
        <div className="round-actions card">
          <div className="round-actions-title">Continue deliberating</div>
          <p className="settings-muted">
            Every member responds, then the chairman updates the synthesis. You approve each round’s cost separately.{' '}
            {remaining > 0
              ? `${remaining} round${remaining === 1 ? '' : 's'} left.`
              : 'The maximum number of rounds has been reached.'}
          </p>
          {error && <div className="notice notice-error" role="alert">{error}</div>}
          {remaining > 0 && (
            <div className="round-options">
              {kinds.map((kind) => (
                <button key={kind} className={`btn round-option ${kind === next ? 'btn-primary' : ''}`}
                  onClick={() => onRequestRound(kind)} disabled={busy}>
                  <strong>{ROUND_LABELS[kind]}</strong>
                  <span>{ROUND_HELP[kind]}</span>
                </button>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
