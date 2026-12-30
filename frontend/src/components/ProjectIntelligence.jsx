import { useState } from 'react';
import { api } from '../api';
import { baseModel, formatUsd, shortModel } from './money';
import { APPROACHES, DEPTHS, PROFILES, resourceChoices } from './questionOptions';
import { Field, Money, Status } from './ui';

const AREAS = [['research', 'Research specialist'], ['engineering', 'Engineering specialist'], ['strategy', 'Strategy specialist']];
const amount = (v) => (v === '' || v == null ? null : Number(v));

/** Project overrides: intelligence, chairman, specialists, budget and links to other projects. */
export default function ProjectIntelligence({ project, settings, projects, onChanged }) {
  const initial = {
    profile: project.profile || '', chairman: project.chairman || '', specialists: { ...project.specialists },
    investigation: project.investigation || 'auto', approach: project.approach || 'auto', resources: project.resources || '',
    daily: project.budget?.daily_usd ?? '', monthly: project.budget?.monthly_usd ?? '', linked: [...project.linked_projects],
  };
  const [form, setForm] = useState(initial);
  const [status, setStatus] = useState(null);
  const [busy, setBusy] = useState(false);
  const models = [...new Set([
    ...(settings?.configs || []).flatMap((c) => [...c.council_models, c.chairman_model]),
    ...Object.values(settings?.specialists || {}), project.chairman, ...Object.values(project.specialists || {}),
  ].filter(Boolean).map(baseModel))];
  const others = projects.filter((p) => p.id !== project.id);

  const save = async () => {
    setBusy(true);
    try {
      await api.updateProject(project.id, {
        profile: form.profile || null, chairman: form.chairman || null,
        specialists: form.specialists, investigation: form.investigation, approach: form.approach, resources: form.resources || null,
        budget: { daily_usd: amount(form.daily), monthly_usd: amount(form.monthly) },
        linked_projects: form.linked,
      });
      setStatus({ type: 'success', text: 'Saved.' });
      await onChanged();
    } catch (e) {
      setStatus({ type: 'error', text: e.message });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card">
      <h2 className="card-title">Intelligence, budget and links</h2>
      <Field label="Intelligence level">
        <select className="field" value={form.profile} onChange={(e) => setForm({ ...form, profile: e.target.value })}>
          {PROFILES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
      </Field>
      <Field label="Budget per question" hint="The most a question here may use, within your limits.">
        <select className="field" value={form.resources} onChange={(e) => setForm({ ...form, resources: e.target.value })}>
          <option value="">Usual setting</option>
          <option value="auto">Automatic</option>
          {resourceChoices(settings?.spending).map((b) => <option key={b.id} value={b.id}>{b.text}</option>)}
        </select>
      </Field>
      <Field label="Research approach"
        hint={APPROACHES.find(([v]) => v === form.approach)?.[2] || 'Decided per question, by how much is at stake and how much there is to find.'}>
        <select className="field" value={form.approach} onChange={(e) => setForm({ ...form, approach: e.target.value })}>
          <option value="auto">Automatic</option>
          {APPROACHES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
      </Field>
      <Field label="How far to look in this project’s sources"
        hint="Automatic decides per question. If money is short it looks less far, and says so.">
        <select className="field" value={form.investigation} onChange={(e) => setForm({ ...form, investigation: e.target.value })}>
          {DEPTHS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
      </Field>
      <Field label="Chairman">
        <select className="field" value={form.chairman} onChange={(e) => setForm({ ...form, chairman: e.target.value })}>
          <option value="">Council setting</option>
          {models.map((m) => <option key={m} value={m}>{shortModel(m)}</option>)}
        </select>
      </Field>
      {AREAS.map(([k, label]) => (
        <Field key={k} label={label}>
          <select className="field" value={form.specialists[k] || ''}
            onChange={(e) => {
              const { [k]: _old, ...rest } = form.specialists;
              setForm({ ...form, specialists: e.target.value ? { ...rest, [k]: e.target.value } : rest });
            }}>
            <option value="">General setting ({shortModel(settings?.specialists?.[k])})</option>
            {models.map((m) => <option key={m} value={m}>{shortModel(m)}</option>)}
          </select>
        </Field>
      ))}
      <p className="settings-hint">
        Spent in this project: today {formatUsd(project.spending.day)}, this month {formatUsd(project.spending.month)}.
      </p>
      <Money label="Project budget per day" placeholder="No project limit" value={form.daily} onChange={(daily) => setForm({ ...form, daily })} />
      <Money label="Project budget per month" placeholder="No project limit" value={form.monthly}
        hint="Applies on top of your overall limits; it can never raise them." onChange={(monthly) => setForm({ ...form, monthly })} />
      {others.length > 0 && (
        <div className="form-field">
          <span className="form-label">May also use material from</span>
          {others.map((p) => (
            <label key={p.id} className="toggle">
              <input type="checkbox" checked={form.linked.includes(p.id)} onChange={() => setForm({
                ...form, linked: form.linked.includes(p.id) ? form.linked.filter((i) => i !== p.id) : [...form.linked, p.id],
              })} />
              {p.name}
            </label>
          ))}
          <span className="settings-hint">One way: the other project does not gain access to this one.</span>
        </div>
      )}
      <Status status={status} />
      <button className="btn btn-primary" onClick={save} disabled={busy || JSON.stringify(form) === JSON.stringify(initial)}>
        {busy ? 'Saving…' : 'Save'}
      </button>
    </section>
  );
}
