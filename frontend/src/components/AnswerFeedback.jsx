import { useState } from 'react';
import { api } from '../api';
import { shortModel } from './money';

/** The owner's own opinion of an answer: the only quality signal that isn't one model judging another. */
export default function AnswerFeedback({ conversationId, index, message }) {
  const [rating, setRating] = useState(message.owner_rating || {});
  const [error, setError] = useState(null);
  const answers = message.stage1 || [];
  if (!answers.length) return null;

  const save = async (next) => {
    const before = rating;
    setRating(next);
    setError(null);
    try {
      await api.rateAnswer(conversationId, index, next);
    } catch (e) {
      setRating(before);
      setError(e.message);
    }
  };
  const vote = (value) => save({ ...rating, value: rating.value === value ? undefined : value });

  return (
    <div className="answer-feedback">
      <button className={`btn ${rating.value === 1 ? 'btn-selected' : ''}`} aria-pressed={rating.value === 1} onClick={() => vote(1)}>Useful</button>
      <button className={`btn ${rating.value === -1 ? 'btn-selected' : ''}`} aria-pressed={rating.value === -1} onClick={() => vote(-1)}>Not useful</button>
      {answers.length > 1 && (
        <select className="field" aria-label="Best answer" value={rating.best || ''}
          onChange={(e) => save({ ...rating, best: e.target.value || undefined })}>
          <option value="">Whose answer was best?</option>
          {answers.map((r) => <option key={r.model} value={r.model}>Best: {shortModel(r.model)}</option>)}
        </select>
      )}
      {error && <div className="notice notice-error">{error}</div>}
    </div>
  );
}
