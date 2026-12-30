import { shortModel } from './money';

/** What a reader must know about an answer: that it was cut off, or that another model than the one asked wrote it. */
export default function Marks({ reply }) {
  return (
    <>
      {reply?.served_model && (
        <div className="notice notice-error">
          OpenRouter reports that this was written by {reply.served_model}, not by the model asked ({shortModel(reply.model || reply.researcher)}).
        </div>
      )}
      {reply?.truncated && <div className="notice notice-warning">This text reached its length limit and may be cut off.</div>}
    </>
  );
}
