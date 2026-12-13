import type { ReactNode } from 'react';
import { Modal } from '@heroui/react';

/* --------------------------------------------------------------- layout bits */

export function Card({
  title,
  description,
  actions,
  children,
  className = '',
}: {
  title?: string;
  description?: string;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
}): ReactNode {
  return (
    <section className={`rounded-2xl border border-border bg-surface p-4 transition-shadow duration-200 hover:shadow-[var(--surface-shadow)] ${className}`}>
      {(title || actions) && (
        <header className="mb-3 flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between sm:gap-3">
          <div className="min-w-0">
            {title && <h3 className="text-sm font-semibold">{title}</h3>}
            {description && <p className="mt-0.5 text-xs text-muted">{description}</p>}
          </div>
          {actions && <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div>}
        </header>
      )}
      {children}
    </section>
  );
}

export function StatCard({
  label,
  value,
  sub,
  accent,
}: {
  label: string;
  value: ReactNode;
  sub?: string;
  accent?: boolean;
}): ReactNode {
  return (
    <div className="rounded-2xl border border-border bg-surface p-4 transition-all duration-200 hover:-translate-y-0.5 hover:shadow-[var(--surface-shadow)]">
      <div className="text-xs text-muted">{label}</div>
      <div className={`mt-1 text-xl font-semibold tracking-tight sm:text-2xl ${accent ? 'text-accent' : ''}`}>
        {value}
      </div>
      {sub && <div className="mt-1 text-[11px] text-muted">{sub}</div>}
    </div>
  );
}

export function BarList({
  items,
  formatValue = (value) => String(value),
  emptyText,
}: {
  items: { label: string; value: number; hint?: string }[];
  formatValue?: (value: number) => string;
  emptyText?: string;
}): ReactNode {
  if (!items.length) {
    return <div className="py-6 text-center text-xs text-muted">{emptyText || '—'}</div>;
  }
  const max = Math.max(1, ...items.map((item) => item.value));
  return (
    <div className="flex flex-col gap-3">
      {items.map((item) => (
        <div key={item.label} className="min-w-0">
          <div className="mb-1 flex items-baseline justify-between gap-2 text-xs">
            <span className="truncate font-medium" title={item.label}>{item.label}</span>
            <span className="shrink-0 tabular-nums text-muted">
              {formatValue(item.value)}
              {item.hint && <span className="ml-1 opacity-70">{item.hint}</span>}
            </span>
          </div>
          <div className="h-1.5 overflow-hidden rounded-full bg-default">
            <div
              className="h-full rounded-full bg-accent transition-[width] duration-500"
              style={{ width: `${Math.max(2, (item.value / max) * 100)}%` }}
            />
          </div>
        </div>
      ))}
    </div>
  );
}

export function Badge({
  children,
  tone = 'default',
}: {
  children: ReactNode;
  tone?: 'default' | 'accent' | 'success' | 'danger' | 'muted';
}): ReactNode {
  const cls: Record<string, string> = {
    default: 'bg-default text-foreground',
    accent: 'bg-accent-soft text-accent-soft-foreground',
    success: 'bg-success-soft text-success',
    danger: 'bg-danger-soft text-danger',
    muted: 'text-muted',
  };
  return (
    <span className={`inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-medium ${cls[tone]}`}>
      {children}
    </span>
  );
}

export function EmptyState({ text }: { text: string }): ReactNode {
  return <div className="p-8 text-center text-sm text-muted">{text}</div>;
}

/* ------------------------------------------------------------------ inputs */

export function Field({
  label,
  hint,
  children,
}: {
  label?: string;
  hint?: string;
  children: ReactNode;
}): ReactNode {
  return (
    <label className="flex flex-col gap-1.5">
      {label && <span className="text-xs font-medium">{label}</span>}
      {children}
      {hint && <span className="text-[11px] leading-relaxed text-muted">{hint}</span>}
    </label>
  );
}

export function TextInput({
  value,
  onChange,
  placeholder,
  type = 'text',
  mono,
  onEnter,
}: {
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  type?: string;
  mono?: boolean;
  onEnter?: () => void;
}): ReactNode {
  return (
    <input
      type={type}
      value={value}
      spellCheck={false}
      placeholder={placeholder}
      onChange={(e) => onChange(e.target.value)}
      onKeyDown={(e) => {
        if (e.key === 'Enter' && onEnter) onEnter();
      }}
      className={`w-full rounded-lg border border-border bg-field px-3 py-2 text-sm outline-none focus:border-accent ${
        mono ? 'font-mono text-[13px]' : ''
      }`}
    />
  );
}

export function TextArea({
  value,
  onChange,
  placeholder,
  rows = 4,
  mono,
}: {
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  rows?: number;
  mono?: boolean;
}): ReactNode {
  return (
    <textarea
      value={value}
      rows={rows}
      spellCheck={false}
      placeholder={placeholder}
      onChange={(e) => onChange(e.target.value)}
      className={`w-full resize-y rounded-lg border border-border bg-field px-3 py-2 text-sm leading-relaxed outline-none focus:border-accent ${
        mono ? 'font-mono text-[13px]' : ''
      }`}
    />
  );
}

export function Toggle({
  checked,
  onChange,
  label,
}: {
  checked: boolean;
  onChange: (value: boolean) => void;
  label?: ReactNode;
}): ReactNode {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      onClick={() => onChange(!checked)}
      className="inline-flex items-center gap-2"
    >
      <span
        className={`relative h-5 w-9 rounded-full transition-colors ${
          checked ? 'bg-accent' : 'bg-default'
        }`}
      >
        <span
          className={`absolute top-0.5 h-4 w-4 rounded-full bg-white shadow transition-all ${
            checked ? 'left-[18px]' : 'left-0.5'
          }`}
        />
      </span>
      {label && <span className="text-sm">{label}</span>}
    </button>
  );
}

/* ------------------------------------------------------------------ dialogs */

export function AdminModal({
  open,
  title,
  onClose,
  footer,
  children,
  size = 'lg',
}: {
  open: boolean;
  title: string;
  onClose: () => void;
  footer?: ReactNode;
  children: ReactNode;
  size?: 'sm' | 'lg' | 'cover';
}): ReactNode {
  return (
    <Modal isOpen={open} onOpenChange={(o) => !o && onClose()}>
      <Modal.Backdrop variant="blur">
        <Modal.Container size={size}>
          <Modal.Dialog className="flex max-h-[86dvh] flex-col max-sm:w-[92vw]">
            <Modal.Header className="border-b border-separator">
              <Modal.Heading>{title}</Modal.Heading>
            </Modal.Header>
            <Modal.Body className="min-h-0 flex-1 overflow-y-auto">{children}</Modal.Body>
            {footer && (
              <Modal.Footer className="border-t border-separator">{footer}</Modal.Footer>
            )}
          </Modal.Dialog>
        </Modal.Container>
      </Modal.Backdrop>
    </Modal>
  );
}
