import { useEffect, useRef, useState, type ReactNode } from 'react';
import { useApp } from '../../store/AppContext';
import { t } from '../../lib/i18n';

/**
 * Bottom-left mode switcher for the composer.
 *
 * The registry itself is pushed live by the server (`modes:updated`), so a
 * plugin that registers / removes a mode is reflected without a reload. The
 * selected value is per-session and echoed through `mode:changed`, keeping
 * every tab watching the same conversation in sync.
 */
export function ModeSelector(): ReactNode {
  const { modes, sessions, currentSessionId, defaultModeId, setMode } = useApp();
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  const currentSession = currentSessionId
    ? sessions.find((s) => s.id === currentSessionId) || null
    : null;
  const currentId = currentSession?.mode || defaultModeId || 'build';
  const current = modes.find((m) => m.id === currentId) || modes[0] || null;

  useEffect(() => {
    if (!open) return;
    const onDocClick = (event: MouseEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', onDocClick);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDocClick);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  // Mode lists can shrink while the popover is open (plugin unloaded).
  useEffect(() => {
    if (open && modes.length === 0) setOpen(false);
  }, [open, modes.length]);

  const describe = (id: string, description: string, source?: string): string => {
    if (source === 'builtin') return t(`mode_${id}_description`, description || id);
    return description || '';
  };

  const disabled = !currentSessionId || modes.length === 0;

  return (
    <div ref={rootRef} className="relative">
      <button
        type="button"
        className={`flex items-center gap-1.5 rounded-full border border-border/80 bg-surface/80 px-2.5 py-0.5 text-[11px] text-muted transition hover:border-accent/50 hover:bg-accent-soft hover:text-accent-soft-foreground ${
          disabled ? 'cursor-not-allowed opacity-50' : ''
        }`}
        title={
          current
            ? `${t('mode_switch_title', 'Execution mode')}: ${current.name}`
            : t('mode_switch_title', 'Execution mode')
        }
        aria-haspopup="listbox"
        aria-expanded={open}
        disabled={disabled}
        onClick={() => setOpen((value) => !value)}
      >
        <svg
          width="12"
          height="12"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
          className="shrink-0"
        >
          <circle cx="12" cy="12" r="9" />
          <path d="M12 3v3" />
          <path d="M12 18v3" />
          <path d="M3 12h3" />
          <path d="M18 12h3" />
          <circle cx="12" cy="12" r="2.5" fill="currentColor" stroke="none" />
        </svg>
        <span className="max-w-[9rem] truncate font-medium">
          {current ? current.name : t('mode_none', 'No mode')}
        </span>
        <svg
          width="10"
          height="10"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          className={`shrink-0 transition-transform ${open ? 'rotate-180' : ''}`}
        >
          <polyline points="6 9 12 15 18 9" />
        </svg>
      </button>

      {open && (
        <div
          role="listbox"
          aria-label={t('mode_switch_title', 'Execution mode')}
          className="absolute bottom-full left-0 z-40 mb-2 w-72 overflow-hidden rounded-2xl border border-border bg-surface shadow-xl shadow-black/10 backdrop-blur-xl"
        >
          <div className="border-b border-separator/70 px-3 py-2 text-[11px] font-semibold uppercase tracking-wide text-muted">
            {t('mode_switch_title', 'Execution mode')}
          </div>
          <div className="max-h-72 overflow-y-auto p-1.5">
            {modes.map((mode) => {
              const active = mode.id === currentId;
              const description = describe(mode.id, mode.description, mode.source);
              return (
                <button
                  key={mode.id}
                  type="button"
                  role="option"
                  aria-selected={active}
                  className={`flex w-full items-start gap-2 rounded-xl px-2.5 py-2 text-left transition ${
                    active
                      ? 'bg-accent-soft text-accent-soft-foreground'
                      : 'text-foreground hover:bg-surface-hover'
                  }`}
                  onClick={() => {
                    setOpen(false);
                    if (!active) setMode(mode.id);
                  }}
                >
                  <span
                    className={`mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full border ${
                      active ? 'border-accent bg-accent text-accent-foreground' : 'border-border'
                    }`}
                  >
                    {active && (
                      <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3">
                        <polyline points="20 6 9 17 4 12" />
                      </svg>
                    )}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="flex items-center gap-1.5">
                      <span className="truncate text-xs font-medium">{mode.name}</span>
                      <span className="shrink-0 font-mono text-[10px] text-muted">{mode.id}</span>
                      {mode.source === 'plugin' && (
                        <span className="shrink-0 rounded-full bg-accent-soft px-1.5 py-0.5 text-[9px] font-medium text-accent-soft-foreground">
                          {t('mode_source_plugin', 'plugin')}
                        </span>
                      )}
                    </span>
                    {description && (
                      <span className="mt-0.5 block text-[11px] leading-snug text-muted">
                        {description}
                      </span>
                    )}
                  </span>
                </button>
              );
            })}
          </div>
          <div className="border-t border-separator/70 px-3 py-1.5 text-[10px] text-muted">
            {t('mode_hint_command', 'Tip: /mode <name> switches from chat')}
          </div>
        </div>
      )}
    </div>
  );
}
