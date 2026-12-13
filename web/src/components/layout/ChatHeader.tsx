import { useEffect, useState, type ReactNode } from 'react';
import { useApp } from '../../store/AppContext';
import { t } from '../../lib/i18n';
import { confirmDialog } from '../../lib/confirm';
import { showToast } from '../../lib/toast';
import { restartServer } from '../../lib/serverControl';
import { abbreviateHome } from '../../lib/files';
import { getThemeMode, setThemeMode, type ThemeMode } from '../../lib/theme';
import { useAuth } from '../../store/AuthContext';

interface ChatHeaderProps {
  onToggleSidebar: () => void;
  onOpenWorkspacePicker: () => void;
  onOpenAdmin: () => void;
  selectionMode: boolean;
  canSelect: boolean;
  onToggleSelectionMode: () => void;
}

export function ChatHeader({
  onToggleSidebar,
  onOpenWorkspacePicker,
  onOpenAdmin,
  selectionMode,
  canSelect,
  onToggleSelectionMode,
}: ChatHeaderProps): ReactNode {
  const {
    sessions,
    currentSessionId,
    workspaces,
    currentWorkspaceId,
    pendingWorkspaceId,
    defaultWorkspaceId,
    homeDir,
    clearCurrentHistory,
    createNewSession,
    setSessionDigest,
  } = useApp();
  const { isAdmin } = useAuth();

  const [themeMode, setMode] = useState<ThemeMode>(() => getThemeMode());

  useEffect(() => {
    const onChange = (e: Event) => {
      const detail = (e as CustomEvent<{ mode: ThemeMode; theme: 'light' | 'dark' }>).detail;
      if (detail?.mode) setMode(detail.mode);
    };
    window.addEventListener('chiyuki:themechange', onChange);
    return () => window.removeEventListener('chiyuki:themechange', onChange);
  }, []);

  const activeWorkspaceId = currentSessionId ? currentWorkspaceId : pendingWorkspaceId || defaultWorkspaceId;
  const ws = workspaces.find((w) => w.id === activeWorkspaceId) || null;
  const current = sessions.find((s) => s.id === currentSessionId) || null;
  const sessionName = current ? current.name : currentSessionId ? 'Session' : t('no_session', 'No Session');

  // Cycle light -> dark -> system, based on the stored mode (not the resolved theme),
  // so the 'system' state is always reachable and never swallowed by the OS preference.
  const cycleTheme = () => {
    const order: ThemeMode[] = ['light', 'dark', 'system'];
    const idx = order.indexOf(getThemeMode());
    const next = order[(idx + 1) % order.length];
    setThemeMode(next);
  };

  return (
    <header className="flex items-center justify-between gap-2 border-b border-separator/70 bg-surface/70 px-3 py-2 backdrop-blur-xl sm:gap-3 sm:px-4 sm:py-3">
      <div className="flex min-w-0 items-center gap-3">
        <button
          type="button"
          className="icon-btn flex h-9 w-9 items-center justify-center rounded-xl text-muted transition hover:bg-surface-hover hover:text-foreground active:scale-95 md:h-8 md:w-8"
          title={t('btn_toggle_sidebar', 'Toggle sidebar')}
          onClick={onToggleSidebar}
        >
          <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <line x1="3" y1="6" x2="21" y2="6" />
            <line x1="3" y1="12" x2="21" y2="12" />
            <line x1="3" y1="18" x2="21" y2="18" />
          </svg>
        </button>
        <div className="min-w-0">
          <h2 className="truncate text-sm font-semibold">{sessionName}</h2>
          <button
            type="button"
            className={`mt-0.5 flex max-w-full items-center gap-1.5 text-[11px] transition hover:text-accent ${
              ws && ws.exists === false ? 'text-danger' : 'text-muted'
            }`}
            title={ws ? ws.path : t('choose_workspace', 'Choose workspace')}
            onClick={onOpenWorkspacePicker}
          >
            <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="shrink-0">
              <path d="M22 19a2 2 0 01-2 2H4a2 2 0 01-2-2V5a2 2 0 012-2h5l2 3h9a2 2 0 012 2z" />
            </svg>
            <span className="truncate">
              {ws ? `${ws.name} · ${abbreviateHome(ws.path, homeDir)}` : t('choose_workspace', 'Choose workspace')}
            </span>
          </button>
        </div>
      </div>

      <div className="flex shrink-0 items-center gap-1">
        <button
          type="button"
          disabled={!canSelect && !selectionMode}
          aria-pressed={selectionMode}
          className={`icon-btn flex h-9 w-9 items-center justify-center rounded-xl transition active:scale-95 disabled:cursor-not-allowed disabled:opacity-35 md:h-8 md:w-8 ${
            selectionMode
              ? 'bg-accent-soft text-accent'
              : 'text-muted hover:bg-surface-hover hover:text-foreground'
          }`}
          title={
            selectionMode
              ? t('exit_selection', 'Exit selection')
              : t('select_messages', 'Select messages')
          }
          onClick={onToggleSelectionMode}
        >
          {selectionMode ? (
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
              <line x1="18" y1="6" x2="6" y2="18" />
              <line x1="6" y1="6" x2="18" y2="18" />
            </svg>
          ) : (
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M9 11l3 3L22 4" />
              <path d="M21 12v7a2 2 0 01-2 2H5a2 2 0 01-2-2V5a2 2 0 012-2h11" />
            </svg>
          )}
        </button>
        <button
          type="button"
          className="icon-btn flex h-9 w-9 items-center justify-center rounded-xl text-muted transition hover:bg-surface-hover hover:text-foreground active:scale-95 md:h-8 md:w-8"
          title={
            themeMode === 'light'
              ? t('theme_light', 'Light')
              : themeMode === 'dark'
                ? t('theme_dark', 'Dark')
                : t('theme_system', 'System')
          }
          onClick={cycleTheme}
        >
          {themeMode === 'light' ? (
            <svg className="theme-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <circle cx="12" cy="12" r="4" />
              <line x1="12" y1="2" x2="12" y2="4" />
              <line x1="12" y1="20" x2="12" y2="22" />
              <line x1="4.9" y1="4.9" x2="6.3" y2="6.3" />
              <line x1="17.7" y1="17.7" x2="19.1" y2="19.1" />
              <line x1="2" y1="12" x2="4" y2="12" />
              <line x1="20" y1="12" x2="22" y2="12" />
              <line x1="4.9" y1="19.1" x2="6.3" y2="17.7" />
              <line x1="17.7" y1="6.3" x2="19.1" y2="4.9" />
            </svg>
          ) : themeMode === 'dark' ? (
            <svg className="theme-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <path d="M21 12.79A9 9 0 1111.21 3 7 7 0 0021 12.79z" />
            </svg>
          ) : (
            <svg className="theme-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <path d="M12 8a2.83 2.83 0 0 0 4 4 4 4 0 1 1-4-4" />
              <path d="M12 2v2" />
              <path d="M12 20v2" />
              <path d="m4.9 4.9 1.4 1.4" />
              <path d="m17.7 17.7 1.4 1.4" />
              <path d="M2 12h2" />
              <path d="M20 12h2" />
              <path d="m6.3 17.7-1.4 1.4" />
              <path d="m19.1 4.9-1.4 1.4" />
            </svg>
          )}
        </button>
        {isAdmin && (<>
        <button
          type="button"
          className="icon-btn hidden h-9 w-9 items-center justify-center rounded-xl text-muted transition hover:bg-surface-hover hover:text-foreground active:scale-95 sm:flex md:h-8 md:w-8"
          title={t('btn_restart_app', '重启程序')}
          onClick={async () => {
            const ok = await confirmDialog({
              title: t('admin_system_confirm_restart_title', '重启程序？'),
              description: t(
                'admin_system_confirm_restart_desc',
                '正在执行的任务和模型输出会被中断，进程将在几秒内重启。',
              ),
              confirmLabel: t('admin_system_restart_confirm_btn', '重启'),
              danger: true,
            });
            if (!ok) return;
            const accepted = await restartServer();
            if (!accepted) showToast(t('admin_system_restart_failed', '重启请求失败'), 'error');
          }}
        >
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <path d="M18.36 6.64a9 9 0 11-12.73 0" />
            <line x1="12" y1="2" x2="12" y2="12" />
          </svg>
        </button>
        <button
          type="button"
          className="icon-btn flex h-9 w-9 items-center justify-center rounded-xl text-muted transition hover:bg-surface-hover hover:text-foreground active:scale-95 md:h-8 md:w-8"
          title={t('admin_title', 'Admin Panel')}
          onClick={onOpenAdmin}
        >
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <rect x="3" y="3" width="7" height="7" rx="1.5" />
            <rect x="14" y="3" width="7" height="7" rx="1.5" />
            <rect x="3" y="14" width="7" height="7" rx="1.5" />
            <rect x="14" y="14" width="7" height="7" rx="1.5" />
          </svg>
        </button>
        </>)}
        {current && (
          <button
            type="button"
            className={`icon-btn hidden h-9 w-9 items-center justify-center rounded-xl transition hover:bg-surface-hover active:scale-95 sm:flex md:h-8 md:w-8 ${
              current.workspace_digest ? 'text-accent' : 'text-muted hover:text-foreground'
            }`}
            title={
              current.workspace_digest
                ? t('session_digest_on', 'Workspace background: on (click to turn off)')
                : t('session_digest_off', 'Workspace background: off (click to turn on)')
            }
            onClick={() => setSessionDigest(current.id, !current.workspace_digest)}
          >
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <polygon points="12 2 2 7 12 12 22 7 12 2" />
              <polyline points="2 17 12 22 22 17" />
              <polyline points="2 12 12 17 22 12" />
              {!current.workspace_digest && <line x1="3" y1="21" x2="21" y2="3" />}
            </svg>
          </button>
        )}
        <button
          type="button"
          className="icon-btn flex h-9 w-9 items-center justify-center rounded-xl text-muted transition hover:bg-surface-hover hover:text-foreground active:scale-95 md:h-8 md:w-8"
          title={t('btn_new_session', 'New Session')}
          onClick={() => createNewSession()}
        >
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <line x1="12" y1="5" x2="12" y2="19" />
            <line x1="5" y1="12" x2="19" y2="12" />
          </svg>
        </button>
        <button
          type="button"
          className="icon-btn flex h-9 w-9 items-center justify-center rounded-xl text-muted transition hover:bg-danger-soft hover:text-danger active:scale-95 md:h-8 md:w-8"
          title={t('btn_clear_history', 'Clear history')}
          onClick={async () => {
            const ok = await confirmDialog({
              title: t('btn_clear_history', 'Clear history'),
              description: t('delete_session_confirm', 'Clear this conversation?'),
              confirmLabel: t('btn_clear_history', 'Clear'),
              danger: true,
            });
            if (ok) clearCurrentHistory();
          }}
        >
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <polyline points="3 6 5 6 21 6" />
            <path d="M19 6v14a2 2 0 01-2 2H7a2 2 0 01-2-2V6m3 0V4a2 2 0 012-2h4a2 2 0 012 2v2" />
          </svg>
        </button>
      </div>
    </header>
  );
}
