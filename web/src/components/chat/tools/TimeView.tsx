import type { ReactNode } from 'react';
import { t } from '../../../lib/i18n';
import { isRecord, text, type ToolViewProps } from './shared';

/** ``get_current_time`` returns ``{current_time, current_date, timezone}``. */
export function TimeView({ data }: ToolViewProps): ReactNode {
  if (!isRecord(data)) return null;
  const clock = text(data.current_time);
  const date = text(data.current_date);
  const zone = text(data.timezone);
  if (!clock && !date) return null;

  return (
    <div className="flex flex-wrap items-center gap-2 rounded-xl border border-separator/60 bg-default/50 px-3 py-2">
      <span className="text-accent">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <circle cx="12" cy="12" r="9" />
          <polyline points="12 7 12 12 15 14" />
        </svg>
      </span>
      <div className="flex min-w-0 flex-col">
        <span className="font-mono text-sm font-medium tabular-nums tracking-wide">
          {clock.split('.')[0]}
        </span>
        <span className="text-[11px] text-muted">
          {[date, zone].filter(Boolean).join(' · ')}
        </span>
      </div>
      <span className="ml-auto text-[10px] uppercase tracking-wide text-muted/60">
        {t('tool_time_now', '现在')}
      </span>
    </div>
  );
}
