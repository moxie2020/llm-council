import { useCallback, useEffect, useState } from 'react';
import { RefreshIcon } from './Icons';
import { api } from '../api';
import { formatUsd, shortModel, MODE_LABELS, ROUND_LABELS, STAGE_LABELS, CATEGORY_LABELS, CATEGORY_HELP } from './money';
import './Spending.css';
import './CouncilSettings.css';

const PERIODS = [
  ['day', 'Today'],
  ['week', 'Week'],
  ['month', 'Month'],
  ['lifetime', 'All time'],
];

const MONEY_FIELDS = [
  ['confirm_threshold_usd', 'Ask for confirmation above', 'Runs whose maximum cost is above this need your approval.'],
  ['per_request_limit_usd', 'Per-request limit', 'A single run that could cost more than this is blocked.'],
  ['daily_limit_usd', 'Daily limit', 'Blocks runs that could push today past this amount.'],
  ['monthly_limit_usd', 'Monthly limit', 'Blocks runs that could push this month past this amount.'],
  ['research_daily_limit_usd', 'Web research per day', 'Counts research and search calls, within the daily limit.'],
  ['autonomous_daily_usd', 'External assistants per day', '$0 keeps paid consultations by assistants switched off.'],
  ['autonomous_monthly_usd', 'External assistants per month', 'For all assistants together, within your overall limits.'],
];

const KIND_LABELS = { ...MODE_LABELS, ...Object.fromEntries(Object.entries(ROUND_LABELS).map(([k, v]) => [k, `${v} round`])) };

const TOKEN_FIELDS = [
  ['stage1_max_tokens', 'Stage 1 answer'],
  ['stage2_max_tokens', 'Stage 2 ranking'],
  ['stage3_max_tokens', 'Stage 3 chairman (also round updates)'],
  ['round_max_tokens', 'Extended rounds (each member)'],
  ['research_max_tokens', 'Web research report'],
  ['research_max_searches', 'Searches per research call (1–10)'],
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

export default function SpendingDashboard({ onOpenConversation }) {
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
      for (const [k] of TOKEN_FIELDS) payload[k] = Math.round(Number(payload[k]));
      const limits = await api.updateLimits(payload);
      setForm({ ...limits });
      await load(period);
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

  const { periods, limits, balance } = data;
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
          {limits.autonomous_daily_usd > 0 && (
            <LimitBar label="External assistants today" spent={data.limit_status.autonomous_day_spent_usd} limit={limits.autonomous_daily_usd} />
          )}
          <div className="stat-grid">
            <div className="stat"><span className="cost-row-sub">This week</span><strong>{formatUsd(periods.week.total)}</strong></div>
            <div className="stat"><span className="cost-row-sub">All time</span><strong>{formatUsd(periods.lifetime.total)}</strong></div>
          </div>
          <p className="settings-hint">
            Totals include confirmed charges, costs computed from token counts, calls whose outcome is unknown
            (counted at their maximum) and reservations for runs in progress.
          </p>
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
            {MONEY_FIELDS.map(([key, label, help]) => (
              <label key={key} className="form-field">
                <span className="form-label">{label}</span>
                <span className="money-input">
                  <span aria-hidden="true">$</span>
                  <input
                    className="field"
                    type="number"
                    inputMode="decimal"
                    min="0"
                    step="0.5"
                    value={form[key]}
                    onChange={(e) => setForm({ ...form, [key]: e.target.value })}
                  />
                </span>
                <span className="settings-hint">{help}</span>
              </label>
            ))}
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
              <summary>Output limits (tokens)</summary>
              <p className="settings-hint">
                Sent as max_tokens on every request, so they cap what each call can cost. Reasoning settings
                add 2,048 / 8,192 / 16,384 tokens (low / medium / high). Too low a limit can cut answers short.
              </p>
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
                      {KIND_LABELS[r.kind] || r.kind} · {r.config_name} · {r.status} · reserved {formatUsd(r.reserved_usd)}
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
