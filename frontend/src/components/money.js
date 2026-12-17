/** USD formatting for costs: small amounts keep enough precision to be useful. */
export function formatUsd(value, { precise = false } = {}) {
  if (value == null || Number.isNaN(value)) return '—';
  const v = Number(value);
  if (v === 0) return '$0.00';
  if (precise || Math.abs(v) < 0.01) return `$${v.toFixed(4)}`;
  return `$${v.toFixed(2)}`;
}

export const STAGE_LABELS = {
  stage1: 'Stage 1 · Answers',
  stage2: 'Stage 2 · Rankings',
  stage3: 'Stage 3 · Chairman',
  rebuttal: 'Rebuttal round',
  reconsideration: 'Reconsideration round',
  round_synthesis: 'Round · Chairman update',
  title: 'Title',
};

export const MODE_LABELS = {
  single: 'Single model',
  comparison: 'Comparison',
  council: 'Full council',
  extended: 'Extended council',
};

export const MODE_HELP = {
  single: 'One model answers on its own.',
  comparison: 'Each member answers independently. No peer review or synthesis.',
  council: 'Independent answers, anonymous peer evaluation, then the chairman’s structured synthesis.',
  extended: 'Full council, then optional rebuttal and reconsideration rounds, each approved separately.',
};

export const ROUND_LABELS = {
  rebuttal: 'Rebuttal',
  reconsideration: 'Reconsideration',
};

export const CATEGORY_LABELS = {
  confirmed: 'Confirmed',
  estimated: 'Computed',
  unconfirmed: 'Unconfirmed',
  reserved: 'Reserved',
};

export const CATEGORY_HELP = {
  confirmed: 'Cost reported by OpenRouter for the request.',
  estimated: 'Computed from reported token counts because no cost was reported.',
  unconfirmed: 'Outcome unknown (timeout, error or interruption): counted at its maximum.',
  reserved: 'Held for calls still in progress.',
};

export const shortModel = (model) => model?.split('/')[1] || model;
