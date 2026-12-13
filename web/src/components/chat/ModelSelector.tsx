import { useEffect, useRef, useState, type ReactNode } from 'react';
import { useApp } from '../../store/AppContext';
import { useAuth } from '../../store/AuthContext';
import { t } from '../../lib/i18n';

/**
 * Composer model switcher.
 *
 * Each conversation defaults to ``follow_config`` (its configuration profile
 * or the global main model). Explicit choices are per-session; the admin panel
 * still controls the global default. API keys are never sent to the browser.
 */
export function ModelSelector(): ReactNode {
  const { modelPresets, sessions, currentSessionId, setModel } = useApp();
  const { isAdmin } = useAuth();
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  const currentSession = sessions.find((s) => s.id === currentSessionId);
  const activeModelId = currentSession?.model_id || 'follow_config';
  const current = modelPresets.find((m) => m.id === activeModelId)
    || { id: 'follow_config', name: t('model_follow_config', '跟随配置'), provider: '', model: '' };
  const effectiveModel = currentSession?.effective_model;
  const effectiveLabel = effectiveModel?.model
    ? [effectiveModel.profile_name, effectiveModel.model].filter(Boolean).join(' · ')
    : '';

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

  useEffect(() => {
    if (open && modelPresets.length === 0) setOpen(false);
  }, [open, modelPresets.length]);

  if (!isAdmin) return null;

  const disabled = modelPresets.length === 0;

  return (
    <div ref={rootRef} className="relative">
      <button
        type="button"
        className={`flex items-center gap-1.5 rounded-full border border-border/80 bg-surface/80 px-2.5 py-0.5 text-[11px] text-muted transition hover:border-accent/50 hover:bg-accent-soft hover:text-accent-soft-foreground ${
          disabled ? 'cursor-not-allowed opacity-50' : ''
        }`}
        title={
          current
            ? `${t('model_selector_title', '主模型')}: ${effectiveLabel || [current.provider, current.model].filter(Boolean).join(' · ') || current.name}`
            : t('model_selector_title', '主模型')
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
          <rect x="4" y="4" width="16" height="16" rx="2" />
          <rect x="9" y="9" width="6" height="6" />
          <line x1="9" y1="1" x2="9" y2="4" />
          <line x1="15" y1="1" x2="15" y2="4" />
          <line x1="9" y1="20" x2="9" y2="23" />
          <line x1="15" y1="20" x2="15" y2="23" />
        </svg>
        <span className="max-w-[9rem] truncate font-medium">
          {current ? current.name : t('model_selector_none', '无模型')}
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
          aria-label={t('model_selector_title', '主模型')}
          className="absolute bottom-full left-0 z-40 mb-2 w-72 overflow-hidden rounded-2xl border border-border bg-surface shadow-xl shadow-black/10 backdrop-blur-xl"
        >
          <div className="border-b border-separator/70 px-3 py-2 text-[11px] font-semibold uppercase tracking-wide text-muted">
            {t('model_selector_title', '主模型')}
          </div>
          <div className="max-h-72 overflow-y-auto p-1.5">
            {modelPresets.map((preset) => {
              const active = preset.id === activeModelId;
              return (
                <button
                  key={preset.id}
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
                    if (!active) setModel(preset.id);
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
                      <span className="truncate text-xs font-medium">{preset.name}</span>
                      <span className="shrink-0 font-mono text-[10px] text-muted">{preset.id}</span>
                    </span>
                    <span className="mt-0.5 block truncate text-[11px] leading-snug text-muted">
                      {preset.id === 'follow_config' && effectiveLabel
                        ? effectiveLabel
                        : [preset.provider, preset.model].filter(Boolean).join(' · ') || preset.id}
                      {preset.supports_vision ? ` · ${t('admin_model_vision_badge', '视觉')}` : ''}
                    </span>
                  </span>
                </button>
              );
            })}
          </div>
          <div className="border-t border-separator/70 px-3 py-1.5 text-[10px] text-muted">
            {t('model_selector_hint', '提示：也可以在聊天中输入 /model <模型名> 切换')}
          </div>
        </div>
      )}
    </div>
  );
}
