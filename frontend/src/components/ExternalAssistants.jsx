import { useCallback, useEffect, useState } from 'react';
import { api } from '../api';
import { formatUsd } from './money';
import { formatDate } from './projectLabels';
import { Money, Status } from './ui';

const BLANK = { name: '', scopes: ['consult', 'knowledge'], project_ids: [], per_request_usd: 0, daily_usd: 0, monthly_usd: 0 };
const BUDGETS = [
  ['per_request_usd', 'Most per consultation'], ['daily_usd', 'Most per day'], ['monthly_usd', 'Most per month'],
];

const toggled = (list, value) => (list.includes(value) ? list.filter((v) => v !== value) : [...list, value]);

function AgentForm({ initial, scopes, projects, onSave, onCancel }) {
  const [form, setForm] = useState(initial);
  const [error, setError] = useState(null);
  const save = async () => {
    try {
      await onSave({ ...form, name: form.name.trim(), ...Object.fromEntries(BUDGETS.map(([k]) => [k, Number(form[k]) || 0])) });
    } catch (e) {
      setError(e.message);
    }
  };
  return (
    <div className="perspective-editor">
      <label className="form-field">
        <span className="form-label">Name</span>
        <input className="field" maxLength={60} placeholder="e.g. Claude Code on my laptop" value={form.name}
          onChange={(e) => setForm({ ...form, name: e.target.value })} />
      </label>
      <div className="form-field">
        <span className="form-label">May</span>
        {Object.entries(scopes).map(([k, text]) => (
          <label key={k} className="toggle">
            <input type="checkbox" checked={form.scopes.includes(k)} onChange={() => setForm({ ...form, scopes: toggled(form.scopes, k) })} />
            {text}
          </label>
        ))}
      </div>
      <div className="form-field">
        <span className="form-label">Projects it can see</span>
        {projects.length === 0 && <span className="settings-hint">You have no projects.</span>}
        {projects.map((p) => (
          <label key={p.id} className="toggle">
            <input type="checkbox" checked={form.project_ids.includes(p.id)}
              onChange={() => setForm({ ...form, project_ids: toggled(form.project_ids, p.id) })} />
            {p.name}
          </label>
        ))}
        <span className="settings-hint">It cannot see any other project, your settings, limits or keys.</span>
      </div>
      {BUDGETS.map(([k, label]) => (
        <Money key={k} label={label} value={form[k]} onChange={(v) => setForm({ ...form, [k]: v })} />
      ))}
      <p className="settings-hint">$0 means it cannot spend anything. The total for all assistants is set under Spending.</p>
      {error && <div className="notice notice-error">{error}</div>}
      <div className="button-row">
        <button className="btn" onClick={onCancel}>Cancel</button>
        <button className="btn btn-primary" onClick={save} disabled={!form.name.trim()}>Save</button>
      </div>
    </div>
  );
}

function NewToken({ agent, onClose }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="notice notice-warning">
      Copy this token for “{agent.name}” now. It is shown only once.
      <pre className="verbatim">{agent.token}</pre>
      Server address: {window.location.origin}/mcp
      <div className="button-row">
        <button className="btn" onClick={() => navigator.clipboard.writeText(agent.token).then(() => setCopied(true)).catch(() => {})}>
          {copied ? 'Copied' : 'Copy token'}
        </button>
        <button className="btn" onClick={onClose}>I have saved it</button>
      </div>
    </div>
  );
}

/** Access for other AI applications over MCP: tokens, scopes, budgets and an activity record. */
export default function ExternalAssistants({ projects = [], onOpenConversation }) {
  const [data, setData] = useState(null);
  const [editing, setEditing] = useState(null); // 'new' | agent id
  const [created, setCreated] = useState(null);
  const [status, setStatus] = useState(null);

  const load = useCallback(() => api.getAgents().then(setData).catch((e) => setStatus({ type: 'error', text: e.message })), []);
  useEffect(() => { load(); }, [load]);

  const act = async (fn, text) => {
    try {
      await fn();
      setStatus({ type: 'success', text });
      await load();
    } catch (e) {
      setStatus({ type: 'error', text: e.message });
    }
  };

  const allowance = data?.limits;

  return (
    <section className="card">
      <h2 className="card-title">External assistants</h2>
      <p className="settings-muted">
        Lets tools such as Claude Code or Codex consult the council or read projects you choose. What they get back is advice;
        it never gives them permission to act.
      </p>
      <details className="history-details">
        <summary>Connecting ChatGPT, Claude and other apps</summary>
        <p className="settings-muted">
          In the app’s connector settings add this address. It then sends you to a page here, where you choose which
          projects it may see. No token needs to be copied.
        </p>
        <pre className="verbatim">{window.location.origin}/mcp</pre>
        <p className="settings-muted">
          Tools that can’t sign in that way can use a token: tap “Add assistant”. New connections start with $0 to spend.
        </p>
      </details>
      {allowance && (
        <div className="notice">
          {allowance.autonomous_on
            ? `Together they may use ${formatUsd(allowance.autonomous_per_assignment_usd)} per assignment and ${formatUsd(allowance.autonomous_monthly_usd)} a month; ${formatUsd(allowance.autonomous_month_spent_usd)} used this month.`
            : 'Paid consultations are off for every assistant until you set an allowance under Spending › Edit limits. Reading projects is free.'}
        </div>
      )}
      {created && <NewToken agent={created} onClose={() => setCreated(null)} />}
      {(data?.agents || []).map((a) => (editing === a.id ? (
        <AgentForm key={a.id} initial={a} scopes={data.scopes} projects={projects} onCancel={() => setEditing(null)}
          onSave={async ({ name, scopes, project_ids, per_request_usd, daily_usd, monthly_usd }) => {
            await api.updateAgent(a.id, { name, scopes, project_ids, per_request_usd, daily_usd, monthly_usd });
            setEditing(null);
            await load();
          }} />
      ) : (
        <div key={a.id} className="member">
          <div className="member-names">
            <span className="member-name">{a.name} {a.via === 'oauth' && <span className="badge">Signed in</span>} {!a.enabled && <span className="badge badge-warn">Paused</span>}</span>
            <span className="settings-hint">
              {a.scopes.join(', ') || 'no permissions'} · {a.project_ids.length} project{a.project_ids.length === 1 ? '' : 's'}
              {' · '}today {formatUsd(a.spent.day)} of {formatUsd(a.daily_usd)} · month {formatUsd(a.spent.month)} of {formatUsd(a.monthly_usd)}
            </span>
            <span className="settings-hint">{a.last_used_at ? `Last used ${formatDate(a.last_used_at, true)}` : 'Never used'}</span>
          </div>
          <div className="button-row">
            <button className="btn" onClick={() => setEditing(a.id)}>Edit</button>
            <button className="btn" onClick={() => act(() => api.updateAgent(a.id, { enabled: !a.enabled }), a.enabled ? 'Paused.' : 'Enabled.')}>
              {a.enabled ? 'Pause' : 'Enable'}
            </button>
            <button className="btn btn-danger"
              onClick={() => window.confirm(`Revoke access for “${a.name}”? It stops working at once.`)
                && act(() => api.deleteAgent(a.id), 'Access revoked.')}>Revoke</button>
          </div>
        </div>
      )))}
      {editing === 'new' ? (
        <AgentForm initial={BLANK} scopes={data.scopes} projects={projects} onCancel={() => setEditing(null)}
          onSave={async (form) => { setCreated(await api.createAgent(form)); setEditing(null); await load(); }} />
      ) : data && <button className="btn btn-block" onClick={() => setEditing('new')}>Add assistant</button>}
      <Status status={status} />
      {data?.activity.length > 0 && (
        <details className="history-details">
          <summary>Recent activity ({data.activity.length})</summary>
          <ul className="cost-rows">
            {data.activity.map((x) => (
              <li key={x.id} className="cost-row">
                <span className="cost-row-main">
                  <span className="cost-row-name">{x.agent_name} · {x.tool}</span>
                  <span className="cost-row-sub">{formatDate(x.created_at, true)} · {x.outcome}{x.detail && ` · ${x.detail}`}</span>
                </span>
                {x.conversation_id && <button className="btn btn-ghost" onClick={() => onOpenConversation(x.conversation_id)}>Open</button>}
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}
