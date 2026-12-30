import { useCallback, useEffect, useState } from 'react';
import { RefreshIcon } from './Icons';
import { api } from '../api';
import { formatUsd, shortModel, MODE_LABELS, ROUND_LABELS, STAGE_LABELS, CATEGORY_LABELS, CATEGORY_HELP } from './money';
import { RESOURCES, resourceChoices } from './questionOptions';
import { Field, Money } from './ui';
import './Spending.css';
import './CouncilSettings.css';

const PERIODS = [
  ['day', 'Today'],
  ['week', 'Week'],
  ['month', 'Month'],
  ['lifetime', 'All time'],
];

const LIMIT_FIELDS = [
  ['confirm_threshold_usd', 'Ask me above', 'Runs that could cost more than this need your approval first.'],
  ['per_request_limit_usd', 'Per assignment', 'The most one question may use, with everything that continues it.'],
  ['daily_limit_usd', 'Per day', 'Stops runs that could push today past this amount.'],
  ['monthly_limit_usd', 'Per month', 'Stops runs that could push this month past this amount.'],
  ['research_daily_limit_usd', 'Web research per day', 'For calls that may search the web. Part of the daily limit.'],
];
const ASSISTANT_FIELDS = [
  ['autonomous_per_assignment_usd', 'Per assignment', 'With $0 here or per month, assistants cannot spend anything.'],
  ['autonomous_monthly_usd', 'Per month', 'For all assistants together. Part of your overall monthly limit.'],
  ['autonomous_daily_usd', 'Per day', 'Leave empty for no separate daily limit.'],
];
const RESOURCE_FIELDS = RESOURCES.map(([id, name, about]) => [`resource_${id}_usd`, name, about]);
const MONEY_FIELDS = [...LIMIT_FIELDS, ...ASSISTANT_FIELDS, ...RESOURCE_FIELDS];
const FIELD_NAMES = {
  ...Object.fromEntries(LIMIT_FIELDS), ...Object.fromEntries(ASSISTANT_FIELDS.map(([k, name]) => [k, `Assistants, ${name.toLowerCase()}`])),
  exceptions_enabled: 'One-time approvals above the limits',
};

const KIND_LABELS = { ...MODE_LABELS, ...Object.fromEntries(Object.entries(ROUND_LABELS).map(([k, v]) => [k, `${v} round`])) };

const TOKEN_FIELDS = [
  ['stage1_max_tokens', 'Stage 1 answer'],
  ['stage2_max_tokens', 'Stage 2 ranking'],
  ['stage3_max_tokens', 'Stage 3 chairman (also round updates)'],
  ['round_max_tokens', 'Extended rounds (each member)'],
  ['research_max_tokens', 'Research report'],
  ['title_max_tokens', 'Title'],
];

function Breakdown({ totals }) {
  const parts = ['confirmed', 'estimated', 'unconfirmed', 'reserved'];
  return (
    <ul className="breakdown">
      {parts.map((k) => (
        <li key={k}>
          <span className={`cost-cat cost-cat-${k}`}>{CATEGORY_LABELS[k]}</span>
          <span>{formatUsd(totals[k])}</span>
        </li>
      ))}
    </ul>
  );
}

function LimitBar({ label, spent, limit }) {
  const pct = limit > 0 ? Math.min(100, (spent / limit) * 100) : 100;
  const level = pct >= 90 ? 'bad' : pct >= 70 ? 'warn' : 'ok';
  return (
    <div className="limit-bar">
      <div className="limit-bar-top">
        <span className="cost-row-name">{label}</span>
        <span>
          <strong>{formatUsd(spent)}</strong> <span className="cost-row-sub">of {formatUsd(limit)}</span>
        </span>
      </div>
      <div
        className="limit-track"
        role="progressbar"
        aria-label={`${label} spending`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(pct)}
      >
        <div className={`limit-fill limit-${level}`} style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

const shown = (v) => (v == null ? 'none' : typeof v === 'boolean' ? (v ? 'on' : 'off') : formatUsd(v));

/** The proposed operating budget next to what applies now. Filling it in changes nothing until it is saved. */
function ProposedBudget({ proposed, limits, onFill }) {
  const parts = [
    ['Operating budget', proposed.limits, 'Fill in this budget'],
    ['Allowance for external assistants', proposed.autonomous, 'Fill in this allowance'],
  ].map(([title, values, action]) => ({ title, values, action, changes: Object.entries(values).filter(([k, v]) => limits[k] !== v) }));
  if (parts.every((p) => p.changes.length === 0)) return null;
  return (
    <details className="history-details">
      <summary>Proposed budget (not active)</summary>
      {parts.filter((p) => p.changes.length > 0).map(({ title, values, action, changes }) => (
        <div key={title}>
          <h3 className="cost-section-title">{title}</h3>
          <ul className="cost-rows">
            {changes.map(([k, v]) => (
              <li key={k} className="cost-row">
                <span className="cost-row-name">{FIELD_NAMES[k] || k}</span>
                <span className="cost-row-amount">{shown(limits[k])} → {shown(v)}</span>
              </li>
            ))}
          </ul>
          <button className="btn btn-block" onClick={() => onFill(values)}>{action}</button>
        </div>
      ))}
      <p className="settings-hint">This only fills in the form below. Your limits change when you tap “Save limits”.</p>
    </details>
  );
}

/** Compare the app's own record with OpenRouter's, and settle calls whose answer never arrived. */
function Reconcile({ unsettled, onDone }) {
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const check = async () => {
    setBusy(true);
    try {
      setResult(await api.reconcile());
      await onDone();
    } catch (e) {
      setResult({ error: e.message });
    } finally {
      setBusy(false);
    }
  };
  const compared = result?.ledger && result.provider;
  return (
    <>
      <p className="settings-hint">
        {unsettled > 0
          ? `The real cost of ${unsettled} call${unsettled === 1 ? '' : 's'} isn’t known, so ${unsettled === 1 ? 'it counts' : 'they count'} at the maximum. OpenRouter may know more.`
          : 'The cost of every finished call is known.'}
      </p>
      <button className="btn btn-block" onClick={check} disabled={busy}>{busy ? 'Checking…' : 'Compare with OpenRouter'}</button>
      {result && (
        <div className={`notice ${result.error ? 'notice-error' : ''}`} role="status">
          {result.error || [
            result.settled > 0 && `${result.settled} call${result.settled === 1 ? '' : 's'} settled.`,
            result.released_usd > 0 && `${formatUsd(result.released_usd)} less is counted than before.`,
            result.open > 0 && `${result.open} still count${result.open === 1 ? 's' : ''} at the maximum. Try again in an hour: only then is it certain that nothing is still running.`,
            result.settled + result.open === 0 && 'Nothing was left to settle.',
          ].filter(Boolean).join(' ')}
          {compared && (
            <ul className="brief-list">
              {[['Today', 'day'], ['This month', 'month']].map(([label, p]) => (
                <li key={p}>
                  {label} (UTC): {formatUsd(result.ledger[p])} here, {result.provider[p] == null ? 'not reported' : formatUsd(result.provider[p])} at OpenRouter
                </li>
              ))}
            </ul>
          )}
          {compared && 'OpenRouter’s totals cover everything done with this key, also outside this app.'}
        </div>
      )}
    </>
  );
}

export default function SpendingDashboard({ onOpenConversation, onLimitsChange, defaultResources = 'auto', onDefaultResources }) {
  const [period, setPeriod] = useState('month');
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [form, setForm] = useState(null);
  const [saving, setSaving] = useState(false);
  const [status, setStatus] = useState(null);
  const [refreshing, setRefreshing] = useState(false);

  const load = useCallback(async (p) => {
    try {
      const d = await api.getSpending(p);
      setData(d);
      setError(null);
      return d;
    } catch (e) {
      setError(e.message);
      return null;
    }
  }, []);

  useEffect(() => {
    api.getSpending(period)
      .then((d) => {
        setData(d);
        setError(null);
        setForm((f) => f || { ...d.limits });
      })
      .catch((e) => setError(e.message));
  }, [period]);

  const refreshBalance = async () => {
    setRefreshing(true);
    try {
      const balance = await api.getBalance(true);
      setData((d) => (d ? { ...d, balance } : d));
    } finally {
      setRefreshing(false);
    }
  };

  const dirty = data && form && JSON.stringify(form) !== JSON.stringify(data.limits);

  const save = async () => {
    setSaving(true);
    setStatus(null);
    try {
      const payload = { ...form };
      for (const [k] of MONEY_FIELDS) payload[k] = Number(payload[k]);
      if (form.autonomous_daily_usd === '' || form.autonomous_daily_usd == null) payload.autonomous_daily_usd = null;
      for (const [k] of TOKEN_FIELDS) payload[k] = Math.round(Number(payload[k]));
      const limits = await api.updateLimits(payload);
      setForm({ ...limits });
      await Promise.all([load(period), onLimitsChange?.()]);
      setStatus({ type: 'success', text: 'Limits saved. They apply to the next run.' });
    } catch (e) {
      setStatus({ type: 'error', text: e.message });
    } finally {
      setSaving(false);
    }
  };

  if (!data) {
    return (
      <div className="settings">
        <div className="settings-inner">
          {error ? <div className="notice notice-error">Could not load spending: {error}</div>
            : <p className="settings-muted">Loading spending…</p>}
        </div>
      </div>
    );
  }

  const { periods, limits, balance, accuracy } = data;
  const money = ([key, label, help]) => (
    <Money key={key} label={label} hint={help} value={form[key]} placeholder={key === 'autonomous_daily_usd' ? 'No daily limit' : undefined}
      onChange={(v) => setForm({ ...form, [key]: v })} />
  );
  const credit = [balance?.credits_remaining_usd, balance?.key_limit_remaining_usd].filter((v) => v != null);

  return (
    <div className="settings">
      <div className="settings-inner">
        {/* ---- Limits status ---- */}
        <section className="card">
          <h2 className="card-title">Spending limits</h2>
          <LimitBar label="Today" spent={periods.day.total} limit={limits.daily_limit_usd} />
          <LimitBar label="This month" spent={periods.month.total} limit={limits.monthly_limit_usd} />
          <LimitBar label="Web research today" spent={data.limit_status.research_day_spent_usd} limit={limits.research_daily_limit_usd} />
          {data.limit_status.autonomous_on && (
            <LimitBar label="External assistants this month" spent={data.limit_status.autonomous_month_spent_usd} limit={limits.autonomous_monthly_usd} />
          )}
          <div className="stat-grid">
            <div className="stat"><span className="cost-row-sub">This week</span><strong>{formatUsd(periods.week.total)}</strong></div>
            <div className="stat"><span className="cost-row-sub">All time</span><strong>{formatUsd(periods.lifetime.total)}</strong></div>
          </div>
          <p className="settings-hint">
            Totals include confirmed charges, costs computed from token counts, calls whose outcome is unknown
            (counted at their maximum) and reservations for runs in progress.
          </p>
          <Reconcile unsettled={data.unsettled} onDone={() => load(period)} />
        </section>

        <section className="card">
          <h2 className="card-title">Budget per question</h2>
          <Field label="Usual budget" hint="Automatic picks one from the question and says why. You can choose another for a single question under Options.">
            <select className="field" value={defaultResources} onChange={(e) => onDefaultResources(e.target.value)}>
              <option value="auto">Automatic</option>
              {resourceChoices(limits).map((b) => <option key={b.id} value={b.id}>{b.text}</option>)}
            </select>
          </Field>
          <p className="settings-hint">A budget is what a question may use, not what it should. It never changes which models answer or how hard they think.</p>
          {accuracy.runs > 0 && (
            <p className="settings-hint">
              {accuracy.runs} finished run{accuracy.runs === 1 ? '' : 's'} in the period below: {formatUsd(accuracy.approved_usd)} approved,{' '}
              {formatUsd(accuracy.expected_usd)} expected, {formatUsd(accuracy.actual_usd)} spent.
              {accuracy.over_approved > 0 && ` ${accuracy.over_approved} went over what was approved.`}
            </p>
          )}
        </section>

        {/* ---- Balance ---- */}
        <section className="card">
          <div className="card-title-row">
            <h2 className="card-title">OpenRouter credit</h2>
            <button className="btn btn-ghost picker-refresh" onClick={refreshBalance} disabled={refreshing}>
              <RefreshIcon /> Refresh
            </button>
          </div>
          {credit.length ? (
            <div className="stat-grid">
              {balance.credits_remaining_usd != null && (
                <div className="stat"><span className="cost-row-sub">Account credit left</span><strong>{formatUsd(balance.credits_remaining_usd)}</strong></div>
              )}
              {balance.key_limit_remaining_usd != null && (
                <div className="stat"><span className="cost-row-sub">API key limit left</span><strong>{formatUsd(balance.key_limit_remaining_usd)}</strong></div>
              )}
            </div>
          ) : (
            <p className="settings-muted">Balance not available{balance?.error ? ` (${balance.error})` : ''}.</p>
          )}
          <p className="settings-hint">Read-only. This app never buys credits; top up on openrouter.ai yourself.</p>
        </section>

        {/* ---- Breakdowns ---- */}
        <section className="card">
          <h2 className="card-title">Breakdown</h2>
          <div className="segmented" role="radiogroup" aria-label="Period">
            {PERIODS.map(([key, label]) => (
              <button key={key} role="radio" aria-checked={period === key}
                className={period === key ? 'active' : ''} onClick={() => setPeriod(key)}>
                {label}
              </button>
            ))}
          </div>
          <div className="period-total">
            <span className="cost-row-sub">Total</span>
            <strong>{formatUsd(periods[period].total)}</strong>
          </div>
          <Breakdown totals={periods[period]} />

          <h3 className="cost-section-title">By model</h3>
          {data.by_model.length ? (
            <ul className="cost-rows">
              {data.by_model.map((m) => (
                <li key={m.model} className="cost-row">
                  <span className="cost-row-main">
                    <span className="cost-row-name">{shortModel(m.model)}</span>
                    <span className="cost-row-sub">{m.model}</span>
                  </span>
                  <span className="cost-row-amount">{formatUsd(m.total, { precise: true })}</span>
                </li>
              ))}
            </ul>
          ) : <p className="settings-muted">No spending in this period.</p>}

          <h3 className="cost-section-title">By stage</h3>
          {data.by_stage.length ? (
            <ul className="cost-rows">
              {data.by_stage.map((s) => (
                <li key={s.stage} className="cost-row">
                  <span className="cost-row-name">{STAGE_LABELS[s.stage] || s.stage}</span>
                  <span className="cost-row-amount">{formatUsd(s.total, { precise: true })}</span>
                </li>
              ))}
            </ul>
          ) : <p className="settings-muted">No spending in this period.</p>}

          {[['By project', data.by_project, 'project_id'], ['By who asked', data.by_source, 'source']].map(([title, rows, key]) => (
            rows.length > 0 && (
              <div key={title}>
                <h3 className="cost-section-title">{title}</h3>
                <ul className="cost-rows">
                  {rows.map((x) => (
                    <li key={x[key]} className="cost-row">
                      <span className="cost-row-name">{x.name}</span>
                      <span className="cost-row-amount">{formatUsd(x.total, { precise: true })}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )
          ))}
          {data.failed.calls > 0 && (
            <p className="settings-hint">
              {data.failed.calls} call(s) failed or returned nothing usable; {formatUsd(data.failed.counted_usd)} is counted for them.
            </p>
          )}
        </section>

        <section className="card">
          <h2 className="card-title">By conversation</h2>
          {data.by_conversation.length ? (
            <ul className="cost-rows">
              {data.by_conversation.map((c) => (
                <li key={c.conversation_id}>
                  <button className="cost-row cost-row-btn" onClick={() => onOpenConversation(c.conversation_id)}>
                    <span className="cost-row-main">
                      <span className="cost-row-name">{c.title || 'Untitled conversation'}</span>
                      <span className="cost-row-sub">
                        {c.runs} run{c.runs === 1 ? '' : 's'} · {new Date(c.last_run_at).toLocaleDateString()}
                        {c.unconfirmed > 0 ? ' · includes unconfirmed' : ''}
                      </span>
                    </span>
                    <span className="cost-row-amount">{formatUsd(c.total, { precise: true })}</span>
                  </button>
                </li>
              ))}
            </ul>
          ) : <p className="settings-muted">No council runs yet.</p>}
        </section>

        <section className="card">
          <h2 className="card-title">What the labels mean</h2>
          <ul className="legend">
            {Object.entries(CATEGORY_LABELS).map(([k, label]) => (
              <li key={k}><span className={`cost-cat cost-cat-${k}`}>{label}</span> {CATEGORY_HELP[k]}</li>
            ))}
          </ul>
        </section>

        {/* ---- Editable limits ---- */}
        {form && (
          <section className="card">
            <h2 className="card-title">Edit limits</h2>
            <ProposedBudget proposed={data.proposed} limits={limits} onFill={(values) => { setForm({ ...form, ...values }); setStatus(null); }} />
            {LIMIT_FIELDS.map(money)}
            <label className="toggle toggle-row">
              <input type="checkbox" checked={!!form.exceptions_enabled} onChange={(e) => setForm({ ...form, exceptions_enabled: e.target.checked })} />
              <span>
                Let me approve single runs above these limits
                <span className="settings-hint">Each needs its own approval with a stated maximum. Assistants can never do this.</span>
              </span>
            </label>
            <h3 className="cost-section-title">External assistants, on their own</h3>
            {ASSISTANT_FIELDS.map(money)}
            <details className="advanced">
              <summary>What each budget allows</summary>
              {RESOURCE_FIELDS.map(money)}
            </details>
            <label className="toggle toggle-row">
              <input
                type="checkbox"
                checked={!!form.always_confirm}
                onChange={(e) => setForm({ ...form, always_confirm: e.target.checked })}
              />
              <span>Review the cost before every run</span>
            </label>
            <label className="form-field">
              <span className="form-label">Time zone for days and months</span>
              <span className="tz-row">
                <input
                  className="field"
                  value={form.timezone}
                  autoCapitalize="none"
                  autoCorrect="off"
                  spellCheck={false}
                  onChange={(e) => setForm({ ...form, timezone: e.target.value })}
                />
                <button
                  type="button"
                  className="btn"
                  onClick={() => setForm({ ...form, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone })}
                >
                  Use mine
                </button>
              </span>
            </label>

            <details className="advanced">
              <summary>Planned answer length (tokens)</summary>
              <p className="settings-hint">
                What every step is sure to get, plus room for reasoning. The estimate is based on these.
              </p>
              <label className="toggle toggle-row">
                <input type="checkbox" checked={!!form.flexible_output} onChange={(e) => setForm({ ...form, flexible_output: e.target.checked })} />
                <span>Let answers run longer while approved money is left, instead of cutting them off</span>
              </label>
              {TOKEN_FIELDS.map(([key, label]) => (
                <label key={key} className="form-field">
                  <span className="form-label">{label}</span>
                  <input
                    className="field"
                    type="number"
                    inputMode="numeric"
                    min={key === 'title_max_tokens' ? 10 : 256}
                    step="256"
                    value={form[key]}
                    onChange={(e) => setForm({ ...form, [key]: e.target.value })}
                  />
                </label>
              ))}
            </details>

            {status && <div className={`notice notice-${status.type}`} role="status">{status.text}</div>}
            <div className="button-row">
              <button className="btn" disabled={!dirty || saving} onClick={() => setForm({ ...data.limits })}>
                Discard
              </button>
              <button className="btn btn-primary" disabled={!dirty || saving} onClick={save}>
                {saving ? 'Saving…' : 'Save limits'}
              </button>
            </div>
          </section>
        )}

        {/* ---- Recent runs ---- */}
        <section className="card">
          <h2 className="card-title">Recent runs</h2>
          {data.recent_runs.length ? (
            <ul className="cost-rows">
              {data.recent_runs.map((r) => (
                <li key={r.run_id} className="cost-row">
                  <span className="cost-row-main">
                    <span className="cost-row-name">{new Date(r.created_at).toLocaleString()}</span>
                    <span className="cost-row-sub">
                      {KIND_LABELS[r.kind] || r.kind} · {r.config_name} · {r.status} · at most {formatUsd(r.reserved_usd)}
                      {r.exception_usd != null && ' · one-time approval'}{r.assignment_id !== r.run_id && ' · continues an earlier run'}
                    </span>
                  </span>
                  <span className="cost-row-amount">{formatUsd(r.totals.total, { precise: true })}</span>
                </li>
              ))}
            </ul>
          ) : <p className="settings-muted">No council runs yet.</p>}
        </section>
      </div>
    </div>
  );
}
