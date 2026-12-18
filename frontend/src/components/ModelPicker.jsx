import { useEffect, useMemo, useRef, useState } from 'react';
import { CloseIcon, RefreshIcon } from './Icons';
import { formatPrice, formatContext } from './modelFormat';

const PAGE = 60;

/**
 * Full-screen sheet for searching the live OpenRouter catalog.
 * Shows pricing and reasoning support; never picks a model on the user's behalf.
 */
export default function ModelPicker({
  title,
  catalog,
  catalogLoading,
  onRefresh,
  excluded = [],
  onSelect,
  onClose,
}) {
  const [query, setQuery] = useState('');
  const [sort, setSort] = useState('name');
  const [reasoningOnly, setReasoningOnly] = useState(false);
  const [limit, setLimit] = useState(PAGE);
  const [manualId, setManualId] = useState('');
  const searchRef = useRef(null);

  useEffect(() => {
    searchRef.current?.focus();
    const onKey = (e) => e.key === 'Escape' && onClose();
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);

  const filtered = useMemo(() => {
    const tokens = query.toLowerCase().split(/\s+/).filter(Boolean);
    let list = (catalog?.models || []).filter((m) => {
      if (reasoningOnly && !m.supports_reasoning) return false;
      const hay = `${m.id} ${m.name}`.toLowerCase();
      return tokens.every((t) => hay.includes(t));
    });
    // Combined input + output price; unknown (variable) prices sort last either way
    const price = (m) => {
      const { prompt, completion } = m.pricing;
      return prompt == null || completion == null ? null : prompt + completion;
    };
    const byPrice = (dir) => (a, b) => {
      const pa = price(a);
      const pb = price(b);
      if (pa == null) return pb == null ? 0 : 1;
      if (pb == null) return -1;
      return dir * (pa - pb);
    };
    if (sort === 'cheap') list = [...list].sort(byPrice(1));
    else if (sort === 'expensive') list = [...list].sort(byPrice(-1));
    else if (sort === 'newest') list = [...list].sort((a, b) => (b.created || 0) - (a.created || 0));
    else if (sort === 'context') list = [...list].sort((a, b) => (b.context_length || 0) - (a.context_length || 0));
    return list;
  }, [catalog, query, sort, reasoningOnly]);

  const catalogDown = catalog && !catalog.available;
  const trimmedManual = manualId.trim();

  return (
    <div className="sheet-backdrop" onClick={onClose}>
      <div
        className="sheet"
        role="dialog"
        aria-modal="true"
        aria-label={title}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="sheet-header">
          <h2>{title}</h2>
          <button className="icon-btn" onClick={onClose} aria-label="Close">
            <CloseIcon />
          </button>
        </div>

        <div className="picker-controls">
          <input
            ref={searchRef}
            className="field"
            type="search"
            placeholder="Search models, e.g. claude opus"
            aria-label="Search models"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setLimit(PAGE);
            }}
          />
          <div className="picker-filters">
            <select className="field" value={sort} onChange={(e) => {
              setSort(e.target.value);
              setLimit(PAGE);
            }} aria-label="Sort by">
              <option value="name">Sort: Name</option>
              <option value="cheap">Sort: Cheapest</option>
              <option value="expensive">Sort: Most expensive</option>
              <option value="newest">Sort: Newest</option>
              <option value="context">Sort: Largest context</option>
            </select>
            <label className="toggle">
              <input
                type="checkbox"
                checked={reasoningOnly}
                onChange={(e) => {
                  setReasoningOnly(e.target.checked);
                  setLimit(PAGE);
                }}
              />
              <span>Reasoning</span>
            </label>
          </div>
          <div className="picker-status">
            <span>
              {catalogLoading
                ? 'Loading catalog…'
                : catalog?.available
                  ? `${filtered.length} of ${catalog.models.length} models · prices per 1M tokens`
                  : 'Catalog unavailable'}
            </span>
            <button className="btn btn-ghost picker-refresh" onClick={onRefresh} disabled={catalogLoading}>
              <RefreshIcon /> Refresh
            </button>
          </div>
        </div>

        <div className="picker-list">
          {catalogDown && (
            <div className="notice notice-warning picker-manual">
              <p>
                The OpenRouter catalog could not be loaded{catalog.error ? ` (${catalog.error})` : ''}.
                You can still enter a model ID exactly. It will be marked unverified and checked
                again before the council runs.
              </p>
              <form
                className="manual-row"
                onSubmit={(e) => {
                  e.preventDefault();
                  if (trimmedManual && !excluded.includes(trimmedManual)) onSelect(trimmedManual);
                }}
              >
                <input
                  className="field mono"
                  placeholder="vendor/model-id"
                  aria-label="Model ID"
                  value={manualId}
                  onChange={(e) => setManualId(e.target.value)}
                  autoCapitalize="none"
                  autoCorrect="off"
                  spellCheck={false}
                />
                <button className="btn btn-primary" disabled={!trimmedManual || excluded.includes(trimmedManual)}>
                  Use
                </button>
              </form>
            </div>
          )}

          {filtered.slice(0, limit).map((m) => {
            const taken = excluded.includes(m.id);
            return (
              <button
                key={m.id}
                className="picker-item"
                disabled={taken}
                onClick={() => onSelect(m.id)}
              >
                <span className="picker-item-top">
                  <span className="picker-item-name">{m.name}</span>
                  {taken && <span className="badge">Selected</span>}
                </span>
                <span className="picker-item-id mono">{m.id}</span>
                <span className="picker-item-meta">
                  <span>{formatPrice(m.pricing.prompt)} in · {formatPrice(m.pricing.completion)} out</span>
                  {m.context_length ? <span>{formatContext(m.context_length)} ctx</span> : null}
                  {m.supports_reasoning && <span className="badge badge-info">Reasoning</span>}
                </span>
              </button>
            );
          })}

          {filtered.length > limit && (
            <button className="btn btn-block picker-more" onClick={() => setLimit((l) => l + PAGE)}>
              Show more ({filtered.length - limit} remaining)
            </button>
          )}

          {catalog?.available && filtered.length === 0 && (
            <p className="picker-empty">No models match “{query}”.</p>
          )}
        </div>
      </div>
    </div>
  );
}
