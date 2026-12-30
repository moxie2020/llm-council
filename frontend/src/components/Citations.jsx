/** Web pages the search tool returned for an answer. */
export default function Citations({ items, title = 'Pages found by web search' }) {
  if (!items?.length) return null;
  return (
    <details className="history-details">
      <summary>{title} ({items.length})</summary>
      <ul className="source-list">
        {items.map((c) => (
          <li key={c.url} className="source-main">
            <a className="source-link" href={c.url} target="_blank" rel="noopener noreferrer nofollow">{c.title || c.url}</a>
            <span className="settings-hint">{c.url}</span>
          </li>
        ))}
      </ul>
    </details>
  );
}
