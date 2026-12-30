/** Small form pieces shared by the management screens. */

export function Status({ status }) {
  if (!status) return null;
  return <div className={`notice notice-${status.type}`} role="status">{status.text}</div>;
}

export function Field({ label, hint, children }) {
  return (
    <label className="form-field">
      <span className="form-label">{label}</span>
      {children}
      {hint && <span className="settings-hint">{hint}</span>}
    </label>
  );
}

export function Money({ label, hint, value, onChange, placeholder }) {
  return (
    <Field label={label} hint={hint}>
      <span className="money-input">
        <span aria-hidden="true">$</span>
        <input className="field" type="number" inputMode="decimal" min="0" step="0.5" value={value ?? ''}
          placeholder={placeholder} onChange={(e) => onChange(e.target.value)} />
      </span>
    </Field>
  );
}
