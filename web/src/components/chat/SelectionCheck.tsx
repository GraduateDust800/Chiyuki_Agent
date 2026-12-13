import type { ReactNode } from 'react';

/** Round checkbox shown in the left gutter while multi-select is active. */
export function SelectionCheck({ selected }: { selected: boolean }): ReactNode {
  return (
    <span
      aria-hidden="true"
      className={`pointer-events-none flex h-[18px] w-[18px] items-center justify-center rounded-md border transition ${
        selected
          ? 'border-accent bg-accent text-accent-foreground shadow-sm shadow-accent/30'
          : 'border-border bg-surface text-transparent'
      }`}
    >
      <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3.5" strokeLinecap="round" strokeLinejoin="round">
        <polyline points="20 6 9 17 4 12" />
      </svg>
    </span>
  );
}
