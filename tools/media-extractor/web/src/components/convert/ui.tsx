// Small shared form pieces. Styling comes from the tokens and component classes in index.css.
import { useEffect, useId, useState, type ReactNode } from "react";
import { formatTime, parseTime } from "../../lib/converter";

/** A labelled control, stacked: label, control, optional hint. */
export function Field({ label, children, hint }: { label: string; children: ReactNode; hint?: ReactNode }) {
  return (
    <label className="flex min-w-0 flex-col gap-1">
      <span className="text-s text-ink-2">{label}</span>
      {children}
      {hint && <span className="text-s text-ink-3">{hint}</span>}
    </label>
  );
}

export function Select<T extends string>({
  value,
  onChange,
  options,
  disabled,
  label,
}: {
  value: T;
  onChange: (v: T) => void;
  options: { value: T; label: string; disabled?: boolean }[];
  disabled?: boolean;
  label?: string;
}) {
  return (
    <select
      value={value}
      disabled={disabled}
      aria-label={label}
      onChange={(e) => onChange(e.target.value as T)}
      className="ctl w-full"
    >
      {options.map((o) => (
        <option key={o.value} value={o.value} disabled={o.disabled}>
          {o.label}
        </option>
      ))}
    </select>
  );
}

export function Check({
  checked,
  onChange,
  children,
  disabled,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  children: ReactNode;
  disabled?: boolean;
}) {
  return (
    <label className="flex items-center gap-2">
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      {children}
    </label>
  );
}

/** Radio list (one option per line), with an optional hint under each. */
export function Radios<T extends string>({
  value,
  onChange,
  options,
  label,
}: {
  value: T;
  onChange: (v: T) => void;
  options: { value: T; label: string; hint?: ReactNode }[];
  label: string;
}) {
  const name = useId();
  return (
    <fieldset className="flex flex-col gap-1.5">
      <legend className="mb-1 text-s text-ink-2">{label}</legend>
      {options.map((o) => (
        <label key={o.value} className="flex items-start gap-2">
          <input
            type="radio"
            name={name}
            value={o.value}
            checked={value === o.value}
            onChange={() => onChange(o.value)}
            className="mt-0.5"
          />
          <span className="min-w-0">
            {o.label}
            {o.hint && value === o.value && <span className="block text-s wrap-anywhere text-ink-3">{o.hint}</span>}
          </span>
        </label>
      ))}
    </fieldset>
  );
}

/** Collapsed section for secondary settings; `summary` says what's set inside. */
export function More({ title, summary, children }: { title: string; summary: string; children: ReactNode }) {
  return (
    <details className="more">
      <summary>
        <span className="flex-none">{title}</span>
        <span className="truncate text-ink-3">{summary}</span>
      </summary>
      <div className="mt-3 flex flex-col gap-3">{children}</div>
    </details>
  );
}

/** A panel section with a small heading. */
export function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-3 border-b border-line px-4 py-4 last:border-b-0">
      <h3 className="text-m font-semibold">{title}</h3>
      {children}
    </section>
  );
}

/**
 * Time field: accepts "1:23.5" or seconds; commits on blur or Enter.
 * Invalid text is committed as `badText` and stays visible, marked invalid, until fixed.
 */
export function TimeInput({
  value,
  badText,
  onCommit,
  placeholder,
  ariaLabel,
}: {
  value: number | null;
  badText?: string;
  onCommit: (v: number | null, badText?: string) => void;
  placeholder?: string;
  ariaLabel: string;
}) {
  const [text, setText] = useState(badText ?? formatTime(value));
  useEffect(() => setText(badText ?? formatTime(value)), [value, badText]);

  const commit = () => {
    const v = parseTime(text);
    if (v !== null && Number.isNaN(v)) onCommit(value, text);
    else if (v !== value || badText !== undefined) onCommit(v);
    else setText(formatTime(value));
  };

  return (
    <input
      type="text"
      inputMode="decimal"
      value={text}
      aria-label={ariaLabel}
      aria-invalid={badText !== undefined}
      placeholder={placeholder}
      onChange={(e) => setText(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          commit();
        }
      }}
      className="ctl w-time font-mono tabular-nums"
    />
  );
}

/** Thin progress bar. */
export function Meter({ value, label }: { value: number; label: string }) {
  const pct = Math.min(100, Math.max(0, value));
  return (
    <div className="meter" role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pct)}>
      <span style={{ width: `${pct}%` }} />
    </div>
  );
}

/** Full-page "drop to add" overlay while files are dragged over the page. */
export function DropOverlay() {
  return (
    <div className="pointer-events-none fixed inset-0 z-50 flex items-center justify-center bg-accent-wash p-6">
      <div className="rounded-2 border-2 border-dashed border-accent bg-canvas px-8 py-6 text-l font-semibold text-accent-ink">
        Drop to add to Convert
      </div>
    </div>
  );
}
