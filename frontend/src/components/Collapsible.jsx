import { useState, useId } from 'react';
import { ChevronIcon } from './Icons';

/** A stage card whose body can be collapsed by tapping its header. */
export default function Collapsible({ title, subtitle, defaultOpen = true, className = '', children }) {
  const [open, setOpen] = useState(defaultOpen);
  const bodyId = useId();

  return (
    <section className={`stage collapsible ${open ? 'open' : 'closed'} ${className}`}>
      <button
        type="button"
        className="collapsible-header"
        aria-expanded={open}
        aria-controls={bodyId}
        onClick={() => setOpen((o) => !o)}
      >
        <span className="collapsible-heading">
          <span className="stage-title">{title}</span>
          {subtitle && <span className="collapsible-subtitle">{subtitle}</span>}
        </span>
        <span className="chevron"><ChevronIcon /></span>
      </button>
      {open && (
        <div id={bodyId} className="collapsible-body">
          {children}
        </div>
      )}
    </section>
  );
}
