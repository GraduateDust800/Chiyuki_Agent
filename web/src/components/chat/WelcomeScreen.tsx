import type { ReactNode } from 'react';
import { useApp } from '../../store/AppContext';
import { t } from '../../lib/i18n';
import { getConfig } from '../../lib/config';
import { abbreviateHome } from '../../lib/files';

export function WelcomeScreen({ onOpenWorkspacePicker }: { onOpenWorkspacePicker: () => void }): ReactNode {
  const { workspaces, currentSessionId, currentWorkspaceId, pendingWorkspaceId, defaultWorkspaceId, homeDir } = useApp();
  const icon = getConfig().welcome?.icon || { type: 'emoji', value: '✨' };
  const activeWorkspaceId = currentSessionId ? currentWorkspaceId : pendingWorkspaceId || defaultWorkspaceId;
  const ws = workspaces.find((w) => w.id === activeWorkspaceId) || null;

  return (
    <div className="flex h-full flex-col items-center justify-center gap-3 px-6 text-center">
      <div className="animate-rise relative mb-1 flex h-20 w-20 items-center justify-center">
        <div className="absolute inset-0 rounded-full bg-accent/20 blur-2xl" />
        <div className="animate-float relative flex h-16 w-16 items-center justify-center">
          {icon.type === 'image' ? (
            <img src={icon.value} alt="Welcome" className="h-16 w-16 rounded-2xl object-cover shadow-lg" />
          ) : icon.type === 'svg' ? (
            <span dangerouslySetInnerHTML={{ __html: icon.value }} />
          ) : (
            <span className="text-5xl drop-shadow-sm">{icon.value}</span>
          )}
        </div>
      </div>
      <h3 className="animate-rise delay-1 animate-gradient bg-gradient-to-br from-foreground via-accent to-foreground/60 bg-clip-text text-2xl font-semibold tracking-tight text-transparent">
        {t('welcome_title', 'Welcome to Chiyuki Agent')}
      </h3>
      <p className="animate-rise delay-2 text-sm text-muted">{t('welcome_desc', 'Ask anything you want')}</p>
      {ws && (
        <button
          type="button"
          className="animate-rise delay-3 mt-2 flex items-center gap-2 rounded-2xl border border-border bg-surface px-4 py-2 text-xs shadow-sm transition-all hover:border-accent/40 hover:bg-surface-hover hover:shadow-md active:scale-[0.98]"
          onClick={onOpenWorkspacePicker}
        >
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="text-accent">
            <path d="M22 19a2 2 0 01-2 2H4a2 2 0 01-2-2V5a2 2 0 012-2h5l2 3h9a2 2 0 012 2z" />
          </svg>
          <span className="font-medium">{ws.name}</span>
          <span className="text-muted">{abbreviateHome(ws.path, homeDir)}</span>
          <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" className="text-muted">
            <polyline points="6 9 12 15 18 9" />
          </svg>
        </button>
      )}
    </div>
  );
}
