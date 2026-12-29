import { useEffect, useMemo, useState } from 'react';
import { CloseIcon, ChevronIcon } from './Icons';
import { baseModel, formatUsd, shortModel, STAGE_LABELS, MODE_LABELS, ROUND_LABELS } from './money';
import { EFFORT_LABELS } from './questionOptions';
import './Spending.css';

/** Reasoning level per call group, with a note wherever it differs from what was asked. */
function EffortList({ council }) {
  const rows = Object.entries(council?.effort_detail || {});
  if (!rows.length) return null;
  return (
    <section>
      <h3 className="cost-section-title">Reasoning effort</h3>
      <ul className="cost-rows">
        {rows.map(([key, d]) => (
          <li key={key} className="cost-row">
            <span className="cost-row-main">
              <span className="cost-row-name">{key === 'chairman' ? `Chairman · ${shortModel(d.model)}` : shortModel(key)}</span>
              <span className="cost-row-sub">{d.note || d.source}</span>
            </span>
            <span className="cost-row-amount">{EFFORT_LABELS[d.effort] || 'Model default'}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function roleOf(model, council) {
  if (!council) return '';
  const roles = [];
  if (council?.council_models?.some((m) => baseModel(m) === model)) roles.push('Member');
  if (council?.chairman_model === model) roles.push('Chairman');
  if (council?.research?.researcher === model) roles.push('Researcher');
  if (council?.research?.checker === model) roles.push('Research check');
  if (council?.challenger === model) roles.push('Challenger');
  if (!roles.length) roles.push('Title');
  return roles.join(' · ');
}

/**
 * Pre-run cost review: maximum cost by model and stage, limits, balance.
 * mode 'confirm' (required by the server), 'details' (opened by the user),
 * 'round', 'resume' (finish an interrupted run) or 'transcribe' (read a scan).
 */
export default function CostSheet({ data, mode, busy, onConfirm, onCancel }) {
  const [openModel, setOpenModel] = useState(null);
  const estimate = data?.estimate;
  const limits = data?.limits;
  const balance = data?.balance;
  const blocked = data?.blocked;

  useEffect(() => {
    const onKey = (e) => e.key === 'Escape' && onCancel();
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onCancel]);

  const itemsByModel = useMemo(() => {
    const map = {};
    (estimate?.items || []).forEach((i) => {
      (map[i.model] = map[i.model] || []).push(i);
    });
    return map;
  }, [estimate]);

  const total = estimate?.total_usd ?? 0;
  const available = [balance?.credits_remaining_usd, balance?.key_limit_remaining_usd]
    .filter((v) => v != null);
  const remainingCredit = available.length ? Math.min(...available) : null;
  const roundKind = estimate?.round_kind;
  const heading = mode === 'round'
    ? `Approve ${ROUND_LABELS[roundKind]?.toLowerCase() || 'extra'} round`
    : mode === 'resume' ? 'Finish the interrupted run'
    : mode === 'transcribe' ? 'Read pictures and scans'
    : mode === 'confirm' ? 'Confirm this run' : 'Cost estimate';

  return (
    <div className="sheet-backdrop" onClick={onCancel}>
      <div
        className="sheet cost-sheet"
        role="dialog"
        aria-modal="true"
        aria-label={heading}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="sheet-header">
          <h2>{heading}</h2>
          <button className="icon-btn" onClick={onCancel} aria-label="Close">
            <CloseIcon />
          </button>
        </div>

        <div className="cost-sheet-body">
          {estimate && (
            <div className="cost-total">
              <span className="cost-total-label">
                Maximum cost of this {mode === 'round' ? 'round' : mode === 'transcribe' ? 'step' : `run · ${MODE_LABELS[estimate.mode] || 'Council'}`}
              </span>
              <span className="cost-total-value">{formatUsd(total)}</span>
              <span className="cost-total-note">
                Upper bound for every call{estimate.title_enabled ? ' and the title' : ''}, reserved until the run finishes.
                Actual cost is usually much lower.
              </span>
              {(estimate.reasoning_usd > 0 || estimate.research_usd > 0) && (
                <span className="cost-total-note">
                  Includes up to {formatUsd(estimate.reasoning_usd)} for reasoning
                  {estimate.research_usd > 0 && ` and ${formatUsd(estimate.research_usd)} for web research`}.
                </span>
              )}
            </div>
          )}

          {blocked && <div className="notice notice-error" role="alert">{blocked.message}</div>}
          {data?.context && (
            <div className="notice">
              {data.context.instructions || data.context.sources?.length
                ? `Project “${data.context.project_name}”: ${[
                  data.context.instructions && 'instructions',
                  data.context.sources?.length && `${data.context.sources.length} retrieved excerpt${data.context.sources.length === 1 ? '' : 's'}`,
                ].filter(Boolean).join(' and ')} sent with every call except the title; included in this estimate.`
                : `Nothing in project “${data.context.project_name}” matched the question in advance.`}
            </div>
          )}
          {mode === 'resume' && !blocked && (
            <div className="notice">Steps that already finished are kept and are not paid for again. Only the missing ones run.</div>
          )}
          {mode === 'transcribe' && !blocked && (
            <div className="notice">
              {shortModel(data.model)} writes out {data.pages.length} page{data.pages.length === 1 ? '' : 's'} of “{data.filename}”. The original is
              kept unchanged and the result is marked as a machine transcription, which can contain mistakes.
              {data.unsupported_pages.length > 0 && ` Pages ${data.unsupported_pages.join(', ')} can’t be read this way.`}
            </div>
          )}
          {mode === 'round' && !blocked && (
            <div className="notice notice-warning">
              Every extra round needs your approval of its own estimate. The original answers, evaluations and
              synthesis are kept unchanged.
            </div>
          )}
          {mode === 'confirm' && !blocked && (
            <div className="notice notice-warning">
              {limits?.always_confirm
                ? 'You asked to review every run before it is sent.'
                : `This is above your ${formatUsd(limits?.confirm_threshold_usd)} confirmation threshold.`}
            </div>
          )}
          {(data?.warnings || []).map((w) => (
            <div key={w} className="notice notice-warning">{w}</div>
          ))}
          {(estimate?.notes || []).map((n) => (
            <div key={n} className="notice">{n}</div>
          ))}

          {estimate && (
            <section>
              <h3 className="cost-section-title">By model</h3>
              <ul className="cost-rows">
                {estimate.by_model.map(({ model, max_cost_usd }) => {
                  const open = openModel === model;
                  return (
                    <li key={model}>
                      <button
                        className="cost-row cost-row-btn"
                        aria-expanded={open}
                        onClick={() => setOpenModel(open ? null : model)}
                      >
                        <span className="cost-row-main">
                          <span className="cost-row-name">{shortModel(model)}</span>
                          <span className="cost-row-sub">{roleOf(model, data.council)}</span>
                        </span>
                        <span className="cost-row-amount">up to {formatUsd(max_cost_usd)}</span>
                        <span className={`chevron ${open ? 'chevron-open' : ''}`}><ChevronIcon /></span>
                      </button>
                      {open && (
                        <ul className="cost-subrows">
                          {itemsByModel[model].map((i) => (
                            <li key={i.stage} className="cost-subrow">
                              <span>{STAGE_LABELS[i.stage] || i.stage}</span>
                              <span className="cost-row-sub">
                                ≈{i.input_tokens.toLocaleString()} in · ≤{i.max_output_tokens.toLocaleString()} out
                              </span>
                              <span>{formatUsd(i.max_cost_usd)}</span>
                            </li>
                          ))}
                        </ul>
                      )}
                    </li>
                  );
                })}
              </ul>
            </section>
          )}

          <EffortList council={data?.council} />

          {limits && (
            <section>
              <h3 className="cost-section-title">Your limits</h3>
              <ul className="cost-rows">
                <li className="cost-row">
                  <span className="cost-row-main">
                    <span className="cost-row-name">Today</span>
                    <span className="cost-row-sub">
                      {formatUsd(limits.day_spent_usd)} of {formatUsd(limits.daily_limit_usd)} used
                    </span>
                  </span>
                  <span className="cost-row-amount">after: up to {formatUsd(limits.day_spent_usd + total)}</span>
                </li>
                <li className="cost-row">
                  <span className="cost-row-main">
                    <span className="cost-row-name">This month</span>
                    <span className="cost-row-sub">
                      {formatUsd(limits.month_spent_usd)} of {formatUsd(limits.monthly_limit_usd)} used
                    </span>
                  </span>
                  <span className="cost-row-amount">after: up to {formatUsd(limits.month_spent_usd + total)}</span>
                </li>
                <li className="cost-row">
                  <span className="cost-row-main">
                    <span className="cost-row-name">Per request</span>
                    <span className="cost-row-sub">limit {formatUsd(limits.per_request_limit_usd)}</span>
                  </span>
                </li>
              </ul>
            </section>
          )}

          {balance && <section>
            <h3 className="cost-section-title">OpenRouter credit</h3>
            <p className="cost-row-sub">
              {remainingCredit != null
                ? `${formatUsd(remainingCredit)} available`
                : `Balance not available${balance?.error ? ` (${balance.error})` : ''}.`}
              {' '}Credits are never purchased by this app.
            </p>
          </section>}
        </div>

        <div className="sheet-actions">
          <button className="btn" onClick={onCancel} disabled={busy}>Cancel</button>
          <button
            className="btn btn-primary"
            onClick={onConfirm}
            disabled={busy || !!blocked || !estimate}
          >
            {busy ? 'Sending…' : `${mode === 'round' ? 'Run round' : 'Run'} · up to ${formatUsd(total)}`}
          </button>
        </div>
      </div>
    </div>
  );
}
