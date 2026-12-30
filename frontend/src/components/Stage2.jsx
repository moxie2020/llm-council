import { useState } from 'react';
import ReactMarkdown from 'react-markdown';
import Collapsible from './Collapsible';
import Marks from './Marks';
import { baseModel, shortModel } from './money';
import './Stage2.css';

const nameOf = (label, labelToModel) => (labelToModel?.[label] ? shortModel(labelToModel[label]) : label);
const USE_TEXT = {
  combine: 'can be combined', conflict: 'conflicts', standalone: 'works on its own', drop: 'better left out',
};

/** Evaluators saw private codes (or, in older answers, shared letters). Names are filled in here only. */
function withNames(evaluation, labelToModel) {
  let text = evaluation.ranking;
  if (evaluation.codes) {
    Object.entries(evaluation.codes).forEach(([code, label]) => {
      text = text.replaceAll(code, `**${label}, ${nameOf(label, labelToModel)}**`);
    });
    return text;
  }
  Object.entries(labelToModel || {}).forEach(([label, model]) => {
    text = text.replaceAll(label, `**${shortModel(model)}**`);
  });
  return text;
}

/** The count: who won, or why there is no result. */
function Result({ votes, chairman }) {
  if (!votes.sufficient) {
    return <div className="notice notice-warning">No ranking for this question. {votes.reason}</div>;
  }
  const own = votes.ranking.filter((r) => baseModel(r.model) === chairman);
  return (
    <div className="aggregate-rankings">
      <h4>Result</h4>
      <div className="aggregate-list">
        {votes.ranking.map((r) => (
          <div key={r.label} className="aggregate-item">
            <span className="rank-position">#{r.rank}{r.tied ? ' =' : ''}</span>
            <span className="rank-model">{shortModel(r.model)}</span>
            <span className="rank-score">{Math.round(r.score * 100)}%</span>
            <span className="rank-count">{r.independent_voters} independent voter{r.independent_voters === 1 ? '' : 's'}</span>
          </div>
        ))}
      </div>
      {votes.caution && <div className="notice">{votes.caution}</div>}
      {own.length > 0 && (
        <p className="settings-hint">
          The chairman’s own model wrote {own.map((r) => `${r.label} (#${r.rank})`).join(', ')}. The chairman is not told that. Compare its
          synthesis with the other answers if it leans that way.
        </p>
      )}
      <p className="stage-description">{votes.method} This shows what other models preferred, not what is right.</p>
    </div>
  );
}

function Ballots({ votes, labelToModel }) {
  return (
    <details className="history-details">
      <summary>Every ballot ({votes.ballots.length})</summary>
      <ul className="brief-list">
        {votes.ballots.map((b) => (
          <li key={b.model}>
            <strong>{shortModel(b.model)}</strong>: {b.outcome}{b.weight > 0 && b.weight < 1 && `, worth ${b.weight} of a vote`}
            {b.tiers.length > 0 && (
              <span className="settings-hint">
                {b.tiers.map((t) => t.map((l) => nameOf(l, labelToModel)).join(' = ')).join(' › ')}
              </span>
            )}
            {b.problems.map((p) => <span key={p} className="settings-hint">{p}</span>)}
            {b.excluded.length > 0 && (
              <span className="settings-hint">Could not vote on its own work: {b.excluded.join(', ')}</span>
            )}
          </li>
        ))}
      </ul>
    </details>
  );
}

function Criteria({ votes, labelToModel }) {
  const labels = Object.keys(votes.criteria).sort();
  if (!labels.length) return null;
  return (
    <details className="history-details">
      <summary>Scores by criterion</summary>
      {labels.map((label) => (
        <div key={label}>
          <h4>{nameOf(label, labelToModel)}</h4>
          <ul className="criteria">
            {Object.entries(votes.criteria[label]).map(([name, value]) => (
              <li key={name}><span>{name}</span><span className="rank-score">{value.toFixed(1)} / 5</span></li>
            ))}
          </ul>
        </div>
      ))}
    </details>
  );
}

function Components({ votes, labelToModel }) {
  if (!votes.components.length) return null;
  return (
    <details className="history-details">
      <summary>Best parts of each answer ({votes.components.length})</summary>
      <p className="settings-hint">Rated separately, so a strong idea in a low-ranked answer is not lost.</p>
      <ul className="brief-list">
        {votes.components.map((c, i) => (
          <li key={i}>
            <strong>{c.name}</strong> · {nameOf(c.label, labelToModel)} · {c.rating}/5 · {USE_TEXT[c.use] || c.use}
            {c.with.length > 0 && ` with ${c.with.map((l) => nameOf(l, labelToModel)).join(', ')}`}
            {c.reason && <span className="settings-hint">{c.reason}</span>}
          </li>
        ))}
      </ul>
    </details>
  );
}

export default function Stage2({ rankings, votes, labelToModel, aggregateRankings, chairman, defaultOpen = true }) {
  const [activeTab, setActiveTab] = useState(0);
  if (!rankings?.length && !votes) return null;

  const leader = aggregateRankings?.[0];
  const active = rankings[Math.min(activeTab, rankings.length - 1)];
  const subtitle = votes && !votes.sufficient ? 'Too few independent votes for a ranking'
    : leader ? `Top ranked: ${shortModel(leader.model)}` : `${rankings.length} evaluations`;

  return (
    <Collapsible className="stage2" title="Stage 2: Blind evaluation" subtitle={subtitle} defaultOpen={defaultOpen}>
      {votes ? (
        <>
          <Result votes={votes} chairman={chairman} />
          <Components votes={votes} labelToModel={labelToModel} />
          <Criteria votes={votes} labelToModel={labelToModel} />
          <Ballots votes={votes} labelToModel={labelToModel} />
        </>
      ) : aggregateRankings?.length > 0 && (
        <div className="aggregate-rankings">
          <h4>Average rank (lower is better)</h4>
          <div className="aggregate-list">
            {aggregateRankings.map((agg, index) => (
              <div key={agg.model} className="aggregate-item">
                <span className="rank-position">#{index + 1}</span>
                <span className="rank-model">{shortModel(agg.model)}</span>
                <span className="rank-score">Avg: {agg.average_rank.toFixed(2)}</span>
                <span className="rank-count">({agg.rankings_count} votes)</span>
              </div>
            ))}
          </div>
          <p className="stage-description">Rankings are opinions, not proof that an answer is correct.</p>
        </div>
      )}

      {active && (
        <details className="history-details">
          <summary>What the evaluators wrote</summary>
          <p className="stage-description">
            {active.codes
              ? 'Each evaluator got its own random codes and order, and was not told models, roles or authors. Names in bold were added here afterwards. Writing style can still give an author away.'
              : 'Evaluators saw anonymous letters. Names in bold were added here afterwards.'}
          </p>
          <div className="tabs" role="tablist">
            {rankings.map((rank, index) => (
              <button key={index} role="tab" aria-selected={rank === active} className={`tab ${rank === active ? 'active' : ''}`}
                onClick={() => setActiveTab(index)}>{shortModel(rank.model)}</button>
            ))}
          </div>
          <div className="tab-content ranking-content markdown-content">
            <ReactMarkdown>{withNames(active, labelToModel)}</ReactMarkdown>
          </div>
          <Marks reply={active} />
          {active.parsed_ranking?.length > 0 && !votes && (
            <div className="parsed-ranking">
              <strong>Extracted ranking:</strong>
              <ol>{active.parsed_ranking.map((label) => <li key={label}>{nameOf(label, labelToModel)}</li>)}</ol>
            </div>
          )}
        </details>
      )}
    </Collapsible>
  );
}
