/** How the next question should be handled. Mirrors QuestionOptions in backend/planning.py, which refuses unknown fields. */

export const MODES = ['auto', 'single', 'research', 'comparison', 'brainstorm', 'council', 'extended'];

/** '' = whatever the project or council is set to. */
export const PROFILES = [
  ['', 'Council setting'],
  ['auto', 'Automatic'],
  ['economy', 'Economy'],
  ['balanced', 'Balanced'],
  ['high', 'High intelligence'],
  ['maximum', 'Maximum intelligence'],
];

export const PROFILE_LABELS = Object.fromEntries(PROFILES);

export const EFFORT_LABELS = {
  none: 'None', minimal: 'Minimal', low: 'Low', medium: 'Medium', high: 'High', xhigh: 'XHigh', max: 'Max',
};

/** How much money one question may use. Says nothing about models, effort or mode. */
export const RESOURCES = [
  ['economy', 'Economy', 'Routine questions'],
  ['balanced', 'Balanced', 'Ordinary research and evaluation'],
  ['deep', 'Deep', 'Comprehensive research and deliberation'],
  ['exceptional', 'Exceptional', 'Major strategic, legal, technical or financial questions'],
];

export const RESOURCE_LABELS = Object.fromEntries(RESOURCES);

/** Who gathers the evidence, and what the others see of it. */
export const APPROACHES = [
  ['economical', 'Economical', 'One model investigates and the others work from its findings. Cheapest, but everyone shares its blind spots.'],
  ['hybrid', 'Hybrid', 'One model gathers the sources. Everyone gets them without its conclusions, and can look further.'],
  ['independent', 'Fully independent', 'Every member investigates alone. Nothing is shared until all have answered.'],
];

export const APPROACH_LABELS = Object.fromEntries(APPROACHES);

/** How far they may look. */
export const DEPTHS = [
  ['auto', 'Automatic'],
  ['none', 'None: use what is found up front'],
  ['quick', 'Quick look'],
  ['standard', 'Standard'],
  ['deep', 'Deep'],
];

export const DEPTH_LABELS = Object.fromEntries(DEPTHS);

/** Choices that apply to one question and are cleared after it is sent. */
export const BLANK_OPTIONS = {
  resources: '', approach: '', investigation: '', web: '', check: '', challenge: '',
  singleModel: '', role: '', chairman: '', committee: null, researchId: null, researchTitle: '',
  efforts: {}, grounded: false, collection: '', includeHistory: true, continues: null,
};

const CHAIRED = ['auto', 'council', 'extended', 'brainstorm'];
const yes = (choice) => choice === 'yes';

/** Request body fields for a mode, an intelligence level and the per-question options. */
export function requestOptions(mode, profile, o) {
  const alone = mode === 'single' || mode === 'research';
  const body = { mode };
  if (profile) body.profile = profile;
  if ((alone || mode === 'auto') && o.singleModel) body.single_model = o.singleModel;
  if ((mode === 'single' || mode === 'auto') && o.role) body.role = o.role;
  if (CHAIRED.includes(mode) && o.chairman) body.chairman = o.chairman;
  if (!alone && o.committee?.length) {
    body.committee = o.committee.map(({ model, role }) => (role ? { model, role } : { model }));
  }
  if (o.resources) body.resources = o.resources;
  if (o.approach && !alone) body.approach = o.approach;
  if (o.investigation) body.investigation = o.investigation;
  if (o.web && mode !== 'research') body.web = yes(o.web);
  if (o.check && (mode === 'research' || o.approach === 'economical')) body.check = yes(o.check);
  if (o.researchId && mode !== 'research') body.research_id = o.researchId;
  const efforts = Object.fromEntries(Object.entries(o.efforts).filter(([, v]) => v));
  if (Object.keys(efforts).length) body.efforts = efforts;
  if (o.challenge && ['auto', 'council', 'extended'].includes(mode)) body.challenge = yes(o.challenge);
  if (o.grounded) body.grounded = true;
  if (o.collection) body.collection = o.collection;
  if (!o.includeHistory) body.include_history = false;
  if (o.continues) body.continues = o.continues;
  return body;
}

/** How many of the per-question options differ from the defaults. */
export function changedCount(o) {
  return Object.keys(BLANK_OPTIONS).filter((k) => (
    k !== 'researchTitle' && JSON.stringify(o[k]) !== JSON.stringify(BLANK_OPTIONS[k])
  )).length;
}

/** Budget choices with their amounts, and what a lower limit leaves of them. */
export function resourceChoices(limits) {
  const most = limits?.per_request_limit_usd;
  return RESOURCES.map(([id, name, about]) => {
    const usd = limits?.[`resource_${id}_usd`];
    const text = usd == null ? name : `${name}: up to $${usd}${most != null && most < usd ? ` (your limit is $${most})` : ''}`;
    return { id, text, about };
  });
}
