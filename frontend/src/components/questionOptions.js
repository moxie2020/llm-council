/** How the next question should be handled. Mirrors QuestionOptions in backend/runs.py. */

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

export const RESEARCH_OPTIONS = [
  ['', 'Decide from the question'],
  ['none', 'No web research'],
  ['brief', 'One researcher first'],
  ['independent', 'Researcher, then a second model checks it'],
  ['each', 'Every member searches on its own'],
];

/** Choices that apply to one question and are cleared after it is sent. */
export const BLANK_OPTIONS = {
  singleModel: '', role: '', chairman: '', committee: null, research: '', researchId: null, researchTitle: '',
  efforts: {}, grounded: false, collection: '', includeHistory: true,
  investigation: '', challenge: '',
};

/** How far members may look through the project's own sources. '' = what the project says. */
export const INVESTIGATION_OPTIONS = [
  ['auto', 'Automatic'],
  ['none', 'None: use what is found up front'],
  ['quick', 'Quick look'],
  ['standard', 'Standard'],
  ['deep', 'Deep'],
];

export const INVESTIGATION_LABELS = Object.fromEntries(INVESTIGATION_OPTIONS);

const CHAIRED = ['auto', 'council', 'extended', 'brainstorm'];

/** Request body fields for a mode, a profile and the per-question options. */
export function requestOptions(mode, profile, o) {
  const picksModel = mode === 'single' || mode === 'research' || mode === 'auto';
  const body = { mode };
  if (profile) body.profile = profile;
  if (picksModel && o.singleModel) body.single_model = o.singleModel;
  if ((mode === 'single' || mode === 'auto') && o.role) body.role = o.role;
  if (CHAIRED.includes(mode) && o.chairman) body.chairman = o.chairman;
  if (mode !== 'single' && mode !== 'research' && o.committee?.length) {
    body.committee = o.committee.map(({ model, role }) => (role ? { model, role } : { model }));
  }
  if (o.research) body.research = o.research;
  if (o.researchId && mode !== 'research') body.research_id = o.researchId;
  const efforts = Object.fromEntries(Object.entries(o.efforts).filter(([, v]) => v));
  if (Object.keys(efforts).length) body.efforts = efforts;
  if (o.investigation) body.investigation = o.investigation;
  if (o.challenge && ['auto', 'council', 'extended'].includes(mode)) body.challenge = o.challenge === 'yes';
  if (o.grounded) body.grounded = true;
  if (o.collection) body.collection = o.collection;
  if (!o.includeHistory) body.include_history = false;
  return body;
}

/** How many of the per-question options differ from the defaults. */
export function changedCount(o) {
  return Object.keys(BLANK_OPTIONS).filter((k) => (
    k !== 'researchTitle' && JSON.stringify(o[k]) !== JSON.stringify(BLANK_OPTIONS[k])
  )).length;
}
