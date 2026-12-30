import ReactMarkdown from 'react-markdown';
import Collapsible from './Collapsible';
import Citations from './Citations';
import Marks from './Marks';
import { shortModel } from './money';
import { formatDate } from './projectLabels';

const KIND_BADGE = { 'VERIFIED FACT': 'badge-ok', 'SOURCE STATEMENT': 'badge-info' };

function sourceStatus(s) {
  if (s.status === 'opened') return ['badge-ok', 'Opened'];
  if (s.status === 'excerpt') return ['badge-info', 'Excerpt read'];
  if (s.status === 'unavailable') return ['badge-bad', 'Could not be opened'];
  return ['badge-warn', 'Not checked'];
}

function quoteStatus(claim) {
  if (claim.quote_found === true) return ['badge-ok', 'Quote found in source'];
  if (claim.quote_found === false) return ['badge-bad', 'Quote not found in source'];
  return null;
}

/** A research report with the results of its source checks. Links are never vouched for beyond those checks. */
export default function ResearchReport({ record, reused, defaultOpen = false, onSave }) {
  const { claims = [], sources = [], notes = [], lookups = [], check } = record;
  const gathered = record.kind === 'sources'; // sources only, collected for members who judge for themselves
  return (
    <Collapsible className="research" title={reused ? 'Earlier research, reused' : gathered ? 'Sources gathered for everyone' : 'Research'}
      subtitle={`${shortModel(record.researcher)} · ${formatDate(record.created_at)} · ${sources.length} source${sources.length === 1 ? '' : 's'}`}
      defaultOpen={defaultOpen}>
      {record.stale && (
        <div className="notice notice-warning">Gathered {record.age_days} days ago. It may be out of date.</div>
      )}
      {notes.length > 0 && <div className="notice notice-warning">{notes.join('\n')}</div>}
      <Marks reply={{ ...record, model: record.researcher }} />
      {gathered && (
        <p className="settings-hint">
          The members got the sources themselves, not the note below, so that its view of them doesn’t steer theirs.
        </p>
      )}
      <div className="markdown-content"><ReactMarkdown>{record.report}</ReactMarkdown></div>
      {lookups.length > 0 && (
        <details className="history-details">
          <summary>What was looked up ({lookups.length})</summary>
          <ul className="brief-list">{lookups.map((l, i) => <li key={i}>{l}</li>)}</ul>
        </details>
      )}

      {claims.length > 0 && (
        <details className="history-details">
          <summary>Claims and how they were checked ({claims.length})</summary>
          <ul className="source-list">
            {claims.map((c, i) => {
              const q = quoteStatus(c);
              return (
                <li key={i} className="search-result">
                  <span className="entry-head">
                    <span className={`badge ${KIND_BADGE[c.kind] || 'badge-warn'}`}>{c.kind.toLowerCase()}</span>
                    {q && <span className={`badge ${q[0]}`}>{q[1]}</span>}
                  </span>
                  <span>{c.text}</span>
                  {c.quote && <blockquote className="entry-quote">{c.quote}</blockquote>}
                  {c.url && <a className="source-link" href={c.url} target="_blank" rel="noopener noreferrer nofollow">{c.url}</a>}
                  {c.published && <span className="settings-hint">Published {c.published}</span>}
                </li>
              );
            })}
          </ul>
        </details>
      )}
      {sources.length > 0 && (
        <details className="history-details">
          <summary>Sources ({sources.length})</summary>
          <ul className="source-list">
            {sources.map((s) => {
              const [cls, label] = sourceStatus(s);
              return (
                <li key={s.label || s.url} className="search-result">
                  {s.url
                    ? <a className="source-link" href={s.url} target="_blank" rel="noopener noreferrer nofollow">{s.title || s.url}</a>
                    : <span>{s.title || s.reference}</span>}
                  {s.url && <span className="settings-hint">{s.url}</span>}
                  <span className="entry-head">
                    {s.label && <span className="badge">{s.label}</span>}
                    <span className={`badge ${cls}`}>{label}</span>
                    {s.url && !s.from_search && <span className="badge badge-warn">Not returned by the search</span>}
                    {s.published && <span className="settings-hint">Published {s.published}</span>}
                  </span>
                </li>
              );
            })}
          </ul>
        </details>
      )}
      {check && (check.failed ? (
        <div className="notice notice-warning">
          The independent check by {shortModel(check.model)} did not complete. These findings rest on one model.
        </div>
      ) : (
        <div className="research-check">
          <h4 className="cost-section-title">Independent check by {shortModel(check.model)}</h4>
          <div className="markdown-content"><ReactMarkdown>{check.response}</ReactMarkdown></div>
          <Citations items={check.sources} title="Pages the checker found" />
        </div>
      ))}
      <p className="decision-note">
        “Quote found” means only that the words appear in that source, not that they are true.
      </p>
      {onSave && (
        <button type="button" className="btn btn-ghost save-link"
          onClick={() => onSave({ type: 'research' }, { response: record.report, model: record.researcher }, 'Research report')}>
          Save to project…
        </button>
      )}
    </Collapsible>
  );
}
