/** Labels shared by the project screens. Kept in step with backend/projects.py. */
export const ENTRY_LABELS = {
  decision: 'Owner decision',
  recommendation: 'AI recommendation',
  hypothesis: 'Working hypothesis',
  rejected: 'Rejected proposal',
  question: 'Unresolved question',
  founder_statement: 'Owner statement',
  assumption: 'Working assumption',
  parked: 'Parked idea',
  conflict: 'Unresolved conflict',
  risk: 'Risk',
  priority: 'Approved priority',
  dependency: 'Dependency',
  opportunity: 'Opportunity',
};

/** Kinds AI output can be saved as. It can never become a decision or a rejection. */
export const AI_ENTRY_KINDS = ['recommendation', 'hypothesis', 'question', 'assumption', 'conflict', 'risk', 'dependency', 'opportunity'];

export function formatDate(iso, withTime = false) {
  if (!iso) return '';
  // Stored timestamps without a zone are UTC
  const d = new Date(/[zZ]|[+-]\d\d:\d\d$/.test(iso) ? iso : `${iso}Z`);
  if (Number.isNaN(d.getTime())) return iso;
  return withTime ? d.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : d.toLocaleDateString();
}

export const normalizeWs = (text) => (text || '').replace(/\s+/g, ' ').trim();

/** Label for use mid-sentence ("AI" keeps its capitals). */
export const lowerLabel = (kind) => ENTRY_LABELS[kind].toLowerCase().replace(/^ai /, 'AI ');
