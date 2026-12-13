import type { ReactNode } from 'react';
import { t } from '../../lib/i18n';

const CHEVRON_LEFT = (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
    <polyline points="15 18 9 12 15 6" />
  </svg>
);

const CHEVRON_RIGHT = (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
    <polyline points="9 18 15 12 9 6" />
  </svg>
);

/** ``‹ 2 / 3 ›`` switcher between stored replies of the same prompt. */
export function BranchSwitcher({
  count,
  index,
  disabled,
  onSelect,
}: {
  count?: number;
  index?: number;
  disabled?: boolean;
  onSelect: (index: number) => void;
}): ReactNode {
  if (!count || count <= 1) return null;
  const current = Math.max(0, Math.min(index ?? count - 1, count - 1));
  return (
    <div
      className="flex items-center gap-0.5 text-[11px] text-muted"
      aria-label={t('message_versions', 'Reply versions')}
    >
      <button
        type="button"
        aria-label={t('version_prev', 'Previous version')}
        title={t('version_prev', 'Previous version')}
        disabled={disabled || current <= 0}
        onClick={() => onSelect(current - 1)}
        className="flex h-8 w-8 items-center justify-center rounded-lg md:h-7 md:w-7 transition hover:bg-surface-hover hover:text-foreground disabled:cursor-not-allowed disabled:opacity-30 disabled:hover:bg-transparent"
      >
        {CHEVRON_LEFT}
      </button>
      <span className="min-w-[34px] text-center tabular-nums">
        {current + 1} / {count}
      </span>
      <button
        type="button"
        aria-label={t('version_next', 'Next version')}
        title={t('version_next', 'Next version')}
        disabled={disabled || current >= count - 1}
        onClick={() => onSelect(current + 1)}
        className="flex h-8 w-8 items-center justify-center rounded-lg md:h-7 md:w-7 transition hover:bg-surface-hover hover:text-foreground disabled:cursor-not-allowed disabled:opacity-30 disabled:hover:bg-transparent"
      >
        {CHEVRON_RIGHT}
      </button>
    </div>
  );
}
