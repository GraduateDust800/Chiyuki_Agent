import { useEffect, useRef, useState, type ReactNode } from 'react';
import { t } from '../../lib/i18n';
import type { TranscriptFormat } from '../../lib/transcript';

const CLOSE_ICON = (
  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
    <line x1="18" y1="6" x2="6" y2="18" />
    <line x1="6" y1="6" x2="18" y2="18" />
  </svg>
);

const COPY_ICON = (
  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
    <rect x="9" y="9" width="13" height="13" rx="2" ry="2" />
    <path d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1" />
  </svg>
);

const EXPORT_ICON = (
  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
    <path d="M21 15v4a2 2 0 01-2 2H5a2 2 0 01-2-2v-4" />
    <polyline points="7 10 12 15 17 10" />
    <line x1="12" y1="15" x2="12" y2="3" />
  </svg>
);

const CHEVRON_ICON = (
  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
    <polyline points="6 9 12 15 18 9" />
  </svg>
);

function MenuAction({
  label,
  disabled,
  onClick,
}: {
  label: string;
  disabled?: boolean;
  onClick: () => void;
}): ReactNode {
  return (
    <button
      type="button"
      disabled={disabled}
      onClick={onClick}
      className="flex w-full items-center gap-2 px-3 py-1.5 text-left text-xs transition hover:bg-surface-hover disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent"
    >
      {label}
    </button>
  );
}

export function SelectionToolbar({
  selectedCount,
  totalCount,
  allSelected,
  onToggleAll,
  onCopy,
  onExport,
  onExit,
}: {
  selectedCount: number;
  totalCount: number;
  allSelected: boolean;
  onToggleAll: () => void;
  onCopy: () => void;
  onExport: (format: TranscriptFormat, scope: 'selected' | 'all') => void;
  onExit: () => void;
}): ReactNode {
  const [exportOpen, setExportOpen] = useState(false);
  const exportRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!exportOpen) return;
    const dismiss = (e: MouseEvent) => {
      if (exportRef.current && exportRef.current.contains(e.target as Node)) return;
      setExportOpen(false);
    };
    document.addEventListener('mousedown', dismiss);
    return () => document.removeEventListener('mousedown', dismiss);
  }, [exportOpen]);

  const choose = (format: TranscriptFormat, scope: 'selected' | 'all') => {
    setExportOpen(false);
    onExport(format, scope);
  };

  return (
    <div
      role="toolbar"
      aria-label={t('selection_toolbar', 'Selection actions')}
      className="relative z-20 border-t border-separator/70 bg-surface/90 px-3 py-2 backdrop-blur-xl"
    >
      <div className="mx-auto flex w-full max-w-3xl flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={onExit}
          title={t('exit_selection', 'Exit selection')}
          aria-label={t('exit_selection', 'Exit selection')}
          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-muted transition hover:bg-surface-hover hover:text-foreground"
        >
          {CLOSE_ICON}
        </button>

        <span className="shrink-0 text-sm font-semibold tabular-nums">
          {t('selection_count', '{count} selected').replace('{count}', String(selectedCount))}
        </span>

        <button
          type="button"
          onClick={onToggleAll}
          disabled={totalCount === 0}
          className="shrink-0 rounded-lg border border-border px-2.5 py-1.5 text-xs font-medium text-muted transition hover:bg-surface-hover hover:text-foreground disabled:cursor-not-allowed disabled:opacity-40"
        >
          {allSelected
            ? t('selection_clear_all', 'Clear')
            : t('selection_select_all', 'Select all')}
        </button>

        <div className="ml-auto flex items-center gap-1.5">
          <button
            type="button"
            onClick={onCopy}
            disabled={selectedCount === 0}
            title={t('selection_copy', 'Copy selected')}
            className="inline-flex items-center gap-1.5 rounded-lg border border-border px-2.5 py-1.5 text-xs font-medium text-muted transition hover:bg-surface-hover hover:text-foreground disabled:cursor-not-allowed disabled:opacity-40"
          >
            {COPY_ICON}
            <span>{t('selection_copy_short', 'Copy')}</span>
          </button>

          <div ref={exportRef} className="relative">
            <button
              type="button"
              onClick={() => setExportOpen((value) => !value)}
              disabled={totalCount === 0}
              aria-haspopup="menu"
              aria-expanded={exportOpen}
              className="inline-flex items-center gap-1.5 rounded-lg bg-accent px-2.5 py-1.5 text-xs font-medium text-accent-foreground transition hover:brightness-105 disabled:cursor-not-allowed disabled:opacity-40"
            >
              {EXPORT_ICON}
              <span>{t('selection_export', 'Export')}</span>
              {CHEVRON_ICON}
            </button>

            {exportOpen && (
              <div
                role="menu"
                className="animate-menu-pop-up absolute bottom-full right-0 z-[130] mb-2 w-60 overflow-hidden rounded-xl border border-border bg-overlay py-1 shadow-[var(--overlay-shadow)]"
              >
                <div className="px-3 py-1 text-[10px] font-medium uppercase tracking-wide text-muted">
                  {t('selection_selected_scope', 'Selected messages')}
                </div>
                <MenuAction
                  label={t('selection_export_md', 'Markdown (.md)')}
                  disabled={selectedCount === 0}
                  onClick={() => choose('markdown', 'selected')}
                />
                <MenuAction
                  label={t('selection_export_json', 'JSON (.json)')}
                  disabled={selectedCount === 0}
                  onClick={() => choose('json', 'selected')}
                />
                <MenuAction
                  label={t('selection_export_text', 'Plain text (.txt)')}
                  disabled={selectedCount === 0}
                  onClick={() => choose('text', 'selected')}
                />
                <div className="my-1 border-t border-separator" />
                <div className="px-3 py-1 text-[10px] font-medium uppercase tracking-wide text-muted">
                  {t('selection_all_scope', 'Whole conversation')}
                </div>
                <MenuAction
                  label={t('selection_export_all_md', 'Markdown (.md)')}
                  disabled={totalCount === 0}
                  onClick={() => choose('markdown', 'all')}
                />
                <MenuAction
                  label={t('selection_export_all_json', 'JSON (.json)')}
                  disabled={totalCount === 0}
                  onClick={() => choose('json', 'all')}
                />
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
