import ReactMarkdown from 'react-markdown';
import Collapsible from './Collapsible';
import Citations from './Citations';
import { shortModel } from './money';
import { formatDate } from './projectLabels';

const KIND_BADGE = { 'VERIFIED FACT': 'badge-ok', 'SOURCE STATEMENT': 'badge-info' };

function sourceStatus(s) {
  if (s.status === 'opened') return ['badge-ok', 'Opened'];
  if (s.status === 'unavailable') return ['badge-bad', 'Could not be opened'];
  return ['badge-warn', 'Not checked'];
}

function quoteStatus(claim) {
  if (claim.quote_found === true) return ['badge-ok', 'Quote found on page'];
  if (claim.quote_found === false) return ['badge-bad', 'Quote not found on page'];
  return null;
}

/** A research report with the results of its source checks. Links are never vouched for beyond those checks. */
export default function ResearchReport({ record, reused, defaultOpen = false, onSave }) {
  const { claims = [], sources = [], notes = [], check } = record;
  return (
    <Collapsible className="research" title={reused ? 'Earlier research, reused' : 'Web research'}
      subtitle={`${shortModel(record.researcher)} · ${formatDate(record.created_at)} · ${sources.length} source${sources.length === 1 ? '' : 's'}`}
      defaultOpen={defaultOpen}>
      {record.stale && (
        <div className="notice notice-warning">Gathered {record.age_days} days ago. It may be out of date.</div>
      )}
      {notes.length > 0 && <div className="notice notice-warning">{notes.join('\n')}</div>}
      {record.truncated && <div className="notice notice-warning">The report reached its length limit and may be cut off.</div>}
      <div className="markdown-content"><ReactMarkdown>{record.report}</ReactMarkdown></div>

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
                <li key={s.url} className="search-result">
                  <a className="source-link" href={s.url} target="_blank" rel="noopener noreferrer nofollow">{s.title || s.url}</a>
                  <span className="settings-hint">{s.url}</span>
                  <span className="entry-head">
                    <span className={`badge ${cls}`}>{label}</span>
                    {!s.from_search && <span className="badge badge-warn">Not returned by the search</span>}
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
        “Quote found” means only that the words appear on that page, not that they are true.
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
