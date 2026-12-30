import { RESOURCE_LABELS } from './questionOptions';

/** The council's own suggestion for more work: what it would settle, and with what. It runs only if the owner sends it. */
export default function Further({ further, inProject, onInvestigate }) {
  const sources = [further.web && 'the web', further.project && inProject && 'this project’s material'].filter(Boolean).join(' and ');
  return (
    <section className="further">
      <h3>Worth investigating further</h3>
      <p>{further.question}</p>
      {further.value && <p className="settings-hint">What it would settle: {further.value}</p>}
      <p className="settings-hint">
        {[sources && `Using ${sources}`, further.resources && `suggested budget: ${RESOURCE_LABELS[further.resources]}`].filter(Boolean).join(' · ')}
      </p>
      {onInvestigate && <button className="btn" onClick={onInvestigate}>Put this in the question box</button>}
      <p className="settings-hint">Nothing runs until you send it. It counts towards the same assignment as this answer.</p>
    </section>
  );
}
