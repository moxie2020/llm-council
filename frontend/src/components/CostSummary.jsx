import { useState } from 'react';
import { ChevronIcon } from './Icons';
import { formatUsd, shortModel, STAGE_LABELS, CATEGORY_LABELS } from './money';
import './Spending.css';

const STATUS_TEXT = {
  active: 'In progress',
  completed: 'Completed',
  failed: 'Failed',
  interrupted: 'Interrupted',
};

/** Breakdown of what one council run cost, shown under its answer. */
export default function CostSummary({ cost, label = 'Cost' }) {
  const [open, setOpen] = useState(false);
  if (!cost) return null;
  const t = cost.totals;
  const parts = ['confirmed', 'estimated', 'unconfirmed', 'reserved'].filter((k) => t[k] > 0);

  return (
    <div className="cost-summary">
      <button className="cost-summary-header" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <span className="cost-summary-main">
          <span className="cost-summary-amount">{label} {formatUsd(t.total, { precise: t.total < 1 })}</span>
          <span className="cost-row-sub">
            {parts.length ? parts.map((k) => `${CATEGORY_LABELS[k].toLowerCase()} ${formatUsd(t[k])}`).join(' · ') : 'nothing charged'}
            {' · '}approved up to {formatUsd(cost.reserved_usd)}
          </span>
        </span>
        {cost.status !== 'completed' && <span className="badge badge-warn">{STATUS_TEXT[cost.status] || cost.status}</span>}
        <span className={`chevron ${open ? 'chevron-open' : ''}`}><ChevronIcon /></span>
      </button>
      {open && (
        <div className="cost-summary-body">
          <h4 className="cost-section-title">By model</h4>
          <ul className="cost-rows">
            {cost.by_model.map((m) => (
              <li key={m.model} className="cost-row">
                <span className="cost-row-name">{shortModel(m.model)}</span>
                <span className="cost-row-amount">{formatUsd(m.total, { precise: true })}</span>
              </li>
            ))}
          </ul>
          <h4 className="cost-section-title">By stage</h4>
          <ul className="cost-rows">
            {cost.by_stage.map((s) => (
              <li key={s.stage} className="cost-row">
                <span className="cost-row-name">{STAGE_LABELS[s.stage] || s.stage}</span>
                <span className="cost-row-amount">{formatUsd(s.total, { precise: true })}</span>
              </li>
            ))}
          </ul>
          <h4 className="cost-section-title">Calls</h4>
          <ul className="cost-rows">
            {cost.calls.map((c, i) => (
              <li key={i} className="cost-row">
                <span className="cost-row-main">
                  <span className="cost-row-name">{shortModel(c.model)}</span>
                  <span className="cost-row-sub">
                    {STAGE_LABELS[c.stage] || c.stage}
                    {c.prompt_tokens != null && ` · ${c.prompt_tokens} in / ${c.completion_tokens} out`}
                    {c.reasoning_tokens ? ` (${c.reasoning_tokens} reasoning)` : ''}
                    {c.cached_tokens ? ` · ${c.cached_tokens} re-read at a lower price` : ''}
                    {c.searches ? ` · ${c.searches} search${c.searches === 1 ? '' : 'es'}` : ''}
                    {c.error ? ` · ${c.error}` : ''}
                  </span>
                </span>
                <span className="cost-row-amount">
                  {c.category === 'none' ? (c.status === 'blocked' ? 'skipped' : 'not billed') : formatUsd(c.amount_usd, { precise: true })}
                  {c.category !== 'none' && <span className={`cost-cat cost-cat-${c.category}`}>{CATEGORY_LABELS[c.category]}</span>}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
