/** Formatting helpers for model catalog entries (prices are USD per 1M tokens). */
export function formatPrice(perMillion) {
  if (perMillion == null) return 'variable';
  if (perMillion === 0) return 'free';
  if (perMillion < 0.01) return `$${perMillion.toFixed(4)}`;
  if (perMillion < 1) return `$${perMillion.toFixed(3)}`;
  return `$${perMillion.toFixed(2)}`;
}

export function formatContext(tokens) {
  if (!tokens) return '';
  if (tokens >= 1_000_000) return `${+(tokens / 1_000_000).toFixed(1)}M`;
  return `${Math.round(tokens / 1000)}K`;
}
