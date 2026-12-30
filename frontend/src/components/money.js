/** USD formatting for costs: small amounts keep enough precision to be useful. */
export function formatUsd(value, { precise = false } = {}) {
  if (value == null || Number.isNaN(value)) return '—';
  const v = Number(value);
  if (v === 0) return '$0.00';
  if (Math.abs(v) < 0.0001) return 'under $0.0001';
  if (precise || Math.abs(v) < 0.01) return `$${v.toFixed(4)}`;
  return `$${v.toFixed(2)}`;
}

export const STAGE_LABELS = {
  gather: 'Gathering sources',
  search: 'Web searches',
  stage1: 'Stage 1 · Answers',
  investigate: 'Looking through sources',
  stage2: 'Stage 2 · Blind evaluation',
  stage3: 'Stage 3 · Chairman',
  challenge: 'Independent challenge',
  transcribe: 'Reading pictures and scans',
  research: 'Research',
  verify: 'Checking findings',
  research_check: 'Independent research check',
  rebuttal: 'Rebuttal round',
  cross_examination: 'Cross-examination round',
  reconsideration: 'Reconsideration round',
  minority: 'Minority view round',
  develop: 'Idea development round',
  round_synthesis: 'Round · Chairman update',
  title: 'Title',
};

export const MODE_LABELS = {
  auto: 'Automatic',
  single: 'Single model',
  research: 'Web research',
  comparison: 'Comparison',
  brainstorm: 'Brainstorm',
  council: 'Full council',
  extended: 'Extended council',
};

export const MODE_HELP = {
  auto: 'Picks the smallest process that suits the question, and shows why before anything is spent.',
  single: 'One model answers on its own.',
  research: 'Searches the web, then a second model checks the findings.',
  comparison: 'Each member answers independently. No peer review or synthesis.',
  brainstorm: 'Original ideas first. No ranking, no criticism; unusual ideas are kept.',
  council: 'Independent answers, anonymous peer evaluation, then the chairman’s synthesis.',
  extended: 'Full council, then optional further rounds, each approved separately.',
};

export const ROUND_LABELS = {
  rebuttal: 'Rebuttal',
  cross_examination: 'Cross-examination',
  reconsideration: 'Reconsideration',
  minority: 'Minority view',
  develop: 'Develop ideas',
};

export const ROUND_HELP = {
  rebuttal: 'Members answer the criticism of their positions.',
  cross_examination: 'Members question the weakest points in each other’s answers.',
  reconsideration: 'Members say whether they now change their position, and why.',
  minority: 'Members develop the least-favoured answer as strongly as they honestly can.',
  develop: 'Members build on, combine and extend the ideas so far.',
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

/** "vendor/name#2" -> "name (seat 2)" */
export const shortModel = (model) => {
  if (!model) return model;
  const [id, seat] = model.split('#');
  const name = id.split('/')[1] || id;
  return seat ? `${name} (seat ${seat})` : name;
};

export const baseModel = (model) => model?.split('#')[0];
