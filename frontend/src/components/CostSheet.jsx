import { useEffect, useState } from 'react';
import { CloseIcon, ChevronIcon } from './Icons';
import { baseModel, formatUsd, shortModel, STAGE_LABELS, MODE_LABELS, ROUND_LABELS } from './money';
import { APPROACH_LABELS, DEPTH_LABELS, EFFORT_LABELS, RESOURCE_LABELS, resourceChoices } from './questionOptions';
import { Field, Money } from './ui';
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

function rolesOf(model, items, council) {
  const roles = [];
  if (council?.council_models?.some((m) => baseModel(m) === model)) roles.push('Member');
  if (council?.chairman_model === model) roles.push('Chairman');
  if (council?.research?.researcher === model) roles.push('Researcher');
  if (council?.research?.checker === model) roles.push('Research check');
  if (council?.challenger === model) roles.push('Challenger');
  return (roles.length ? roles : [...new Set(items.map((i) => STAGE_LABELS[i.stage] || i.stage))]).join(' · ');
}

/** What the money would be used for, in the order it happens. */
function Plan({ council }) {
  const r = council?.research;
  if (!council?.mode) return null;
  const lines = [
    council.routing && `${MODE_LABELS[council.mode]}: ${council.routing.reason}`,
    r?.reused && 'Earlier research is reused; nothing is looked up again.',
    r?.approach && !r.reused && council.council_models.length > 1 && `Research: ${APPROACH_LABELS[r.approach]?.toLowerCase()}. ${r.reason}`,
    (r?.tier || r?.web) && `Looks ${r.own_sources ? `through this project’s sources${r.web ? ' and the web' : ''}` : 'on the web'}${
      r.tier ? ` (${DEPTH_LABELS[r.tier].toLowerCase()})` : ''}. ${r.depth_reason || ''}`,
    r?.researcher && !r.reused && `${shortModel(r.researcher)} ${r.approach === 'hybrid' ? 'gathers the sources' : 'investigates'} first${
      r.checker ? `, then ${shortModel(r.checker)} checks the findings` : ''}.`,
    council.challenger && `${shortModel(council.challenger)} then argues against the conclusion.`,
  ].filter(Boolean);
  if (!lines.length) return null;
  return (
    <section>
      <h3 className="cost-section-title">What will happen</h3>
      <ul className="brief-list">{lines.map((l) => <li key={l}>{l}</li>)}</ul>
    </section>
  );
}

/** Which budget applies and why, and what a larger one would achieve. */
function Budget({ resources, limits, onRecalculate, busy }) {
  if (!resources) return null;
  const { profile, asked, reason, more, limited_by: limitedBy, exception } = resources;
  return (
    <section>
      <h3 className="cost-section-title">Budget</h3>
      {onRecalculate && !exception ? (
        <Field label="For this question" hint={asked === 'auto' ? `${RESOURCE_LABELS[profile]}. ${reason}` : 'Chosen by you or in your settings.'}>
          <select className="field" value={asked} disabled={busy} onChange={(e) => onRecalculate({ resources: e.target.value })}>
            <option value="auto">Automatic</option>
            {resourceChoices(limits).map((b) => <option key={b.id} value={b.id}>{b.text}</option>)}
          </select>
        </Field>
      ) : <p className="settings-hint">{exception ? 'Set by your one-time approval.' : `${RESOURCE_LABELS[profile]}. ${reason}`}</p>}
      {resources.assignment_spent_usd > 0 && (
        <p className="settings-hint">{formatUsd(resources.assignment_spent_usd)} was already used on this assignment and counts towards it.</p>
      )}
      {more && (
        <div className="notice">
          {limitedBy ? `${limitedBy} holds this below what it could use. ` : ''}
          With about {formatUsd(more.usd)}: {more.gains}
        </div>
      )}
    </section>
  );
}

/** Blocked by a limit: the owner may approve this one run up to a stated amount. */
function ExceptionOffer({ offer, onRecalculate, busy }) {
  const [usd, setUsd] = useState(offer.usd);
  return (
    <section className="exception-offer">
      <h3 className="cost-section-title">Approve once, above your limits</h3>
      <p className="settings-hint">For this run only. Your limits stay as they are, and the run can never use more than the amount you enter.</p>
      <Money label="Most this run may use" value={usd} onChange={setUsd} />
      <button className="btn btn-block" disabled={busy || !(Number(usd) > 0)} onClick={() => onRecalculate({ exception_usd: Number(usd) })}>
        Review with this approval
      </button>
    </section>
  );
}

/**
 * Pre-run cost review: the most a run may use, what it usually uses, and why.
 * mode 'confirm' (required by the server), 'details' (opened by the user),
 * 'round', 'resume' (finish an interrupted run) or 'transcribe' (read a scan).
 * onRecalculate(changes): estimate again with another budget or a one-time approval.
 */
export default function CostSheet({ data, mode, busy, limits: moneyLimits, onConfirm, onCancel, onRecalculate }) {
  const [openModel, setOpenModel] = useState(null);
  const { estimate, limits, balance, blocked, exception } = data || {};

  useEffect(() => {
    const onKey = (e) => e.key === 'Escape' && onCancel();
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onCancel]);

  const stepsOf = (model) => (estimate?.items || []).filter((i) => i.model === model);
  const total = estimate?.total_usd ?? 0;
  const known = [balance?.credits_remaining_usd, balance?.key_limit_remaining_usd].filter((v) => v != null);
  const remainingCredit = known.length ? Math.min(...known) : null;
  const heading = {
    round: `Approve ${ROUND_LABELS[estimate?.round_kind]?.toLowerCase() || 'extra'} round`, resume: 'Finish the interrupted run',
    transcribe: 'Read pictures and scans', confirm: 'Confirm this run',
  }[mode] || 'Cost estimate';
  const what = { round: 'This round', transcribe: 'This step' }[mode] || MODE_LABELS[estimate?.mode] || 'This run';
  const question = mode === 'confirm' || mode === 'details';

  return (
    <div className="sheet-backdrop" onClick={onCancel}>
      <div className="sheet cost-sheet" role="dialog" aria-modal="true" aria-label={heading} onClick={(e) => e.stopPropagation()}>
        <div className="sheet-header">
          <h2>{heading}</h2>
          <button className="icon-btn" onClick={onCancel} aria-label="Close"><CloseIcon /></button>
        </div>

        <div className="cost-sheet-body">
          {estimate && (
            <div className="cost-total">
              <span className="cost-total-label">{what} costs at most</span>
              <span className="cost-total-value">{formatUsd(total)}</span>
              <span className="cost-total-note">
                Usually about <strong>{formatUsd(estimate.typical_usd)}</strong>
                {estimate.typical_runs ? `, going by your last ${estimate.typical_runs} runs of this kind` : ' (a first guess until a few runs have finished)'}.
                What isn’t used is not spent.
              </span>
              {estimate.reasoning_usd > 0 && (
                <span className="cost-total-note">About {formatUsd(estimate.reasoning_usd)} of that is reasoning.</span>
              )}
            </div>
          )}

          {blocked && <div className="notice notice-error" role="alert">{blocked.message}</div>}
          {blocked && exception && onRecalculate && <ExceptionOffer key={exception.usd} offer={exception} onRecalculate={onRecalculate} busy={busy} />}
          {exception?.approved && (
            <div className="notice notice-warning">
              One-time approval of up to {formatUsd(exception.usd)}
              {exception.exceeds.length > 0 ? `, above: ${exception.exceeds.join('; ')}.` : '. This run also fits your ordinary limits.'}
              {' '}<button className="link-btn" onClick={() => onRecalculate?.({ exception_usd: null })}>Withdraw</button>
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
            <div className="notice">
              Every extra round needs your approval of its own estimate. The original answers, evaluations and synthesis are kept unchanged.
            </div>
          )}
          {mode === 'confirm' && !blocked && !exception?.approved && (
            <div className="notice notice-warning">
              {limits?.always_confirm
                ? 'You asked to review every run before it is sent.'
                : `This can cost more than your ${formatUsd(limits?.confirm_threshold_usd)} confirmation threshold.`}
            </div>
          )}
          {(data?.warnings || []).map((w) => <div key={w} className="notice notice-warning">{w}</div>)}
          {(estimate?.notes || []).map((n) => <div key={n} className="notice">{n}</div>)}

          <Budget resources={data?.resources} limits={moneyLimits} busy={busy} onRecalculate={question ? onRecalculate : null} />
          <Plan council={question ? data?.council : null} />

          {data?.context && (
            <p className="settings-hint">
              {data.context.instructions || data.context.sources?.length
                ? `From project “${data.context.project_name}”, every model gets ${[
                  data.context.instructions && 'your instructions',
                  data.context.sources?.length && `${data.context.sources.length} excerpt${data.context.sources.length === 1 ? '' : 's'} that match the question`,
                ].filter(Boolean).join(' and ')}.`
                : `Nothing in project “${data.context.project_name}” matched the question in advance.`}
            </p>
          )}

          {estimate && (
            <section>
              <h3 className="cost-section-title">Usual cost by model</h3>
              <ul className="cost-rows">
                {estimate.by_model.map(({ model, typical_usd: usd }) => {
                  const open = openModel === model;
                  return (
                    <li key={model}>
                      <button className="cost-row cost-row-btn" aria-expanded={open} onClick={() => setOpenModel(open ? null : model)}>
                        <span className="cost-row-main">
                          <span className="cost-row-name">{shortModel(model)}</span>
                          <span className="cost-row-sub">{rolesOf(model, stepsOf(model), data.council)}</span>
                        </span>
                        <span className="cost-row-amount">about {formatUsd(usd)}</span>
                        <span className={`chevron ${open ? 'chevron-open' : ''}`}><ChevronIcon /></span>
                      </button>
                      {open && (
                        <ul className="cost-subrows">
                          {stepsOf(model).map((i, n) => (
                            <li key={`${i.stage}${n}`} className="cost-subrow">
                              <span>{STAGE_LABELS[i.stage] || i.stage}</span>
                              <span className="cost-row-sub">
                                planned for {i.input_tokens.toLocaleString()} tokens in, {i.max_output_tokens.toLocaleString()} out
                                {i.lookups ? ' · looks things up first' : ''}
                              </span>
                              <span>up to {formatUsd(i.max_cost_usd)}</span>
                            </li>
                          ))}
                        </ul>
                      )}
                    </li>
                  );
                })}
              </ul>
              {estimate.required_usd > 0 && question && (
                <p className="settings-hint">
                  Its steps need {formatUsd(estimate.required_usd)} set aside to be sure of finishing. The rest lets models write more or look
                  further where that helps.
                </p>
              )}
            </section>
          )}

          <EffortList council={question ? data?.council : null} />

          {limits && (
            <section>
              <h3 className="cost-section-title">Your limits</h3>
              <ul className="cost-rows">
                {[['Today', limits.day_spent_usd, limits.daily_limit_usd], ['This month', limits.month_spent_usd, limits.monthly_limit_usd]].map(([label, spent, limit]) => (
                  <li key={label} className="cost-row">
                    <span className="cost-row-main">
                      <span className="cost-row-name">{label}</span>
                      <span className="cost-row-sub">{formatUsd(spent)} of {formatUsd(limit)} used</span>
                    </span>
                    <span className="cost-row-amount">after: at most {formatUsd(spent + total)}</span>
                  </li>
                ))}
                <li className="cost-row">
                  <span className="cost-row-main">
                    <span className="cost-row-name">Per assignment</span>
                    <span className="cost-row-sub">limit {formatUsd(limits.per_request_limit_usd)}</span>
                  </span>
                </li>
              </ul>
            </section>
          )}

          {balance && (
            <section>
              <h3 className="cost-section-title">OpenRouter credit</h3>
              <p className="cost-row-sub">
                {remainingCredit != null
                  ? `${formatUsd(remainingCredit)} available.`
                  : `Balance not available${balance.error ? ` (${balance.error})` : ''}.`}
                {' '}Credits are never purchased by this app.
              </p>
            </section>
          )}
        </div>

        <div className="sheet-actions">
          <button className="btn" onClick={onCancel} disabled={busy}>Cancel</button>
          <button className="btn btn-primary" onClick={onConfirm} disabled={busy || !!blocked || !estimate}>
            {busy ? 'One moment…' : `${mode === 'round' ? 'Run round' : 'Run'} · at most ${formatUsd(total)}`}
          </button>
        </div>
      </div>
    </div>
  );
}
