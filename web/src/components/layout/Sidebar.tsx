import { useEffect, useRef, useState, type ReactNode } from 'react';
import { ScrollShadow } from '@heroui/react';
import { useApp } from '../../store/AppContext';
import { t } from '../../lib/i18n';
import { confirmDialog } from '../../lib/confirm';
import { abbreviateHome } from '../../lib/files';
import { AccountMenu } from '../auth/AccountMenu';
import type { SessionSummary, WorkspaceSummary } from '../../types';

const COLLAPSE_KEY = 'chiyuki.collapsedWorkspaces';

function loadCollapsed(): string[] {
  try {
    const raw = localStorage.getItem(COLLAPSE_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

interface SidebarProps {
  onAddWorkspace: () => void;
  onRenameWorkspace: (ws: WorkspaceSummary) => void;
  onRemoveWorkspace: (ws: WorkspaceSummary) => void;
  onRelocateWorkspace: (ws: WorkspaceSummary) => void;
  /** Called when the user picks something; the mobile drawer closes on it. */
  onNavigate?: () => void;
}

export function Sidebar({
  onAddWorkspace,
  onRenameWorkspace,
  onRemoveWorkspace,
  onRelocateWorkspace,
  onNavigate,
}: SidebarProps): ReactNode {
  const {
    workspaces,
    sessions,
    currentSessionId,
    currentWorkspaceId,
    pendingWorkspaceId,
    defaultWorkspaceId,
    homeDir,
    processingBySession,
    switchToSession,
    createNewSession,
    deleteSession,
    renameSession,
  } = useApp();

  const [collapsed, setCollapsed] = useState<string[]>(loadCollapsed);
  const [menu, setMenu] = useState<{ ws: WorkspaceSummary; top: number; left: number } | null>(null);
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const dismiss = (e: MouseEvent) => {
      if (menuRef.current && menuRef.current.contains(e.target as Node)) return;
      setMenu(null);
    };
    document.addEventListener('mousedown', dismiss);
    return () => document.removeEventListener('mousedown', dismiss);
  }, []);

  const activeWorkspaceId = currentSessionId ? currentWorkspaceId : pendingWorkspaceId || defaultWorkspaceId;
  const leave = () => onNavigate?.();

  const toggleCollapsed = (id: string) => {
    setCollapsed((prev) => {
      const next = prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id];
      try {
        localStorage.setItem(COLLAPSE_KEY, JSON.stringify(next));
      } catch {
        /* ignore */
      }
      return next;
    });
  };

  const known: Record<string, boolean> = {};
  workspaces.forEach((w) => {
    known[w.id] = true;
  });
  const ungrouped = sessions.filter((s) => !s.workspace_id || !known[s.workspace_id]);

  const renderSession = (ses: SessionSummary) => (
    <SessionItem
      key={ses.id}
      session={ses}
      active={ses.id === currentSessionId}
      // Server truth, plus the optimistic local flag this tab set the moment it
      // sent a turn (so the spinner appears before the round-trip completes).
      busy={!!ses.running || !!processingBySession[ses.id]}
      onSelect={() => {
        switchToSession(ses.id);
        leave();
      }}
      onDelete={async () => {
        const ok = await confirmDialog({
          title: t('delete_session_title', 'Delete session'),
          description: t('delete_session_confirm', 'Delete this session? This cannot be undone.'),
          confirmLabel: t('settings_memory_delete', 'Delete'),
          danger: true,
        });
        if (ok) deleteSession(ses.id);
      }}
      onRename={(name) => renameSession(ses.id, name)}
    />
  );

  const renderWorkspace = (ws: WorkspaceSummary) => {
    const children = sessions.filter((s) => s.workspace_id === ws.id);
    const isCollapsed = collapsed.includes(ws.id);
    const active = ws.id === activeWorkspaceId;
    return (
      <div key={ws.id} className="px-2">
        <div
          className={`group flex items-center gap-1 rounded-xl px-2 py-1.5 text-sm transition-all ${
            active ? 'bg-accent-soft text-accent-soft-foreground shadow-sm shadow-accent/10' : 'hover:bg-surface-hover'
          }`}
        >
          <button
            type="button"
            className={`flex h-5 w-4 items-center justify-center text-muted transition-transform ${isCollapsed ? '-rotate-90' : ''}`}
            onClick={() => toggleCollapsed(ws.id)}
            aria-label="collapse"
          >
            <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
              <polyline points="6 9 12 15 18 9" />
            </svg>
          </button>
          <button
            type="button"
            className="flex min-w-0 flex-1 items-center gap-2 text-left"
            title={`${ws.path}${ws.exists === false ? '  ⚠ ' + t('ws_missing', 'Folder not found') : ''}`}
            onClick={() => {
              if (children.length) switchToSession(children[0].id);
              else createNewSession(ws.id);
              leave();
            }}
            onDoubleClick={() => onRenameWorkspace(ws)}
          >
            <svg
              width="14"
              height="14"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              className={ws.is_default ? 'text-accent' : 'text-muted'}
            >
              <path d="M22 19a2 2 0 01-2 2H4a2 2 0 01-2-2V5a2 2 0 012-2h5l2 3h9a2 2 0 012 2z" />
            </svg>
            <span className={`truncate font-medium ${ws.exists === false ? 'text-danger' : ''}`}>{ws.name}</span>
            {children.length > 0 && <span className="ml-auto text-xs text-muted">{children.length}</span>}
          </button>
          <button
            type="button"
            className="flex h-6 w-6 items-center justify-center rounded-md hover-reveal text-muted transition hover:bg-default-hover"
            title={t('ws_new_session', 'New session here')}
            onClick={() => {
              createNewSession(ws.id);
              leave();
            }}
          >
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <line x1="12" y1="5" x2="12" y2="19" />
              <line x1="5" y1="12" x2="19" y2="12" />
            </svg>
          </button>
          <button
            type="button"
            className="flex h-6 w-6 items-center justify-center rounded-md hover-reveal text-muted transition hover:bg-default-hover"
            title="More"
            onClick={(e) => {
              const rect = (e.currentTarget as HTMLElement).getBoundingClientRect();
              // Keep the 170px menu inside the window on narrow (drawer) layouts.
              const left = Math.max(8, Math.min(rect.left - 120, window.innerWidth - 178));
              setMenu({ ws, top: rect.bottom + 4, left });
            }}
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor">
              <circle cx="5" cy="12" r="1.6" />
              <circle cx="12" cy="12" r="1.6" />
              <circle cx="19" cy="12" r="1.6" />
            </svg>
          </button>
        </div>
        {!isCollapsed && (
          <div className="ml-3 border-l border-separator pl-1">
            {children.length ? (
              children.map(renderSession)
            ) : (
              <div className="px-3 py-1.5 text-xs text-muted">{t('ws_no_sessions', 'No sessions')}</div>
            )}
          </div>
        )}
      </div>
    );
  };

  return (
    <aside className="flex h-full w-[288px] max-w-[86vw] shrink-0 flex-col border-r border-separator bg-surface/80 backdrop-blur-xl">
      <div className="flex items-center justify-between px-4 py-4">
        <h1 className="flex items-center gap-2.5 text-base font-semibold tracking-tight">
          <span className="flex h-8 w-8 items-center justify-center rounded-xl bg-gradient-to-br from-accent to-accent/70 text-sm text-accent-foreground shadow-lg shadow-accent/30">
            ◆
          </span>
          <span className="bg-gradient-to-r from-foreground to-foreground/60 bg-clip-text text-transparent">
            Chiyuki Agent
          </span>
        </h1>
        <button
          type="button"
          className="icon-btn flex h-8 w-8 items-center justify-center rounded-xl bg-gradient-to-br from-accent to-accent/80 text-accent-foreground shadow-lg shadow-accent/30 transition-all hover:shadow-xl hover:shadow-accent/40 active:scale-95"
          title={t('btn_new_session', 'New Session')}
          onClick={() => {
            createNewSession();
            leave();
          }}
        >
          <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <line x1="12" y1="5" x2="12" y2="19" />
            <line x1="5" y1="12" x2="19" y2="12" />
          </svg>
        </button>
        {/* Only rendered inside the mobile drawer (``onNavigate`` marks it):
            a landscape phone is past ``md``, so a CSS-only ``md:hidden`` would
            wrongly hide this close button there. */}
        {onNavigate && (
          <button
            type="button"
            className="icon-btn ml-1 flex h-8 w-8 items-center justify-center rounded-xl text-muted transition hover:bg-surface-hover hover:text-foreground active:scale-95"
            title={t('btn_close', '关闭')}
            aria-label={t('btn_close', '关闭')}
            onClick={leave}
          >
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <line x1="18" y1="6" x2="6" y2="18" />
              <line x1="6" y1="6" x2="18" y2="18" />
            </svg>
          </button>
        )}
      </div>

      <div className="px-3 pb-2">
        <button
          type="button"
          className="flex w-full items-center justify-center gap-2 rounded-xl border border-dashed border-border px-3 py-2 text-xs text-muted transition-all hover:border-accent/50 hover:bg-accent-soft hover:text-accent-soft-foreground"
          onClick={() => {
            onAddWorkspace();
            leave();
          }}
        >
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <path d="M22 19a2 2 0 01-2 2H4a2 2 0 01-2-2V5a2 2 0 012-2h5l2 3h9a2 2 0 012 2z" />
            <line x1="12" y1="11" x2="12" y2="17" />
            <line x1="9" y1="14" x2="15" y2="14" />
          </svg>
          {t('add_workspace', 'Add workspace')}
        </button>
      </div>

      <ScrollShadow className="flex-1 overflow-y-auto pb-3" hideScrollBar size={40}>
        {workspaces.map(renderWorkspace)}
        {ungrouped.length > 0 && (
          <div className="px-2">
            <div className="mx-2 mt-2 rounded-lg px-2 py-1.5 text-sm text-muted">{t('ws_ungrouped', 'Ungrouped')}</div>
            <div className="ml-3 border-l border-separator pl-1">{ungrouped.map(renderSession)}</div>
          </div>
        )}
        {!workspaces.length && !sessions.length && (
          <div className="px-4 py-6 text-center text-xs text-muted">{t('ws_no_sessions', 'No sessions')}</div>
        )}
      </ScrollShadow>

      <AccountMenu />

      <div className="border-t border-separator px-4 py-2.5 text-xs text-muted">
        <a
          href="https://github.com/anomalyco/thinkcli"
          target="_blank"
          rel="noreferrer"
          className="hover:text-accent"
        >
          {t('about', 'About')}
        </a>
      </div>

      {menu && (
        <div
          ref={menuRef}
          className="animate-menu-pop-down fixed z-[120] w-[170px] overflow-hidden rounded-xl border border-border bg-overlay py-1 shadow-[var(--overlay-shadow)]"
          style={{ top: menu.top, left: menu.left }}
        >
          <MenuItem label={t('ws_rename', 'Rename')} onClick={() => { setMenu(null); leave(); onRenameWorkspace(menu.ws); }} />
          <MenuItem label={t('ws_new_session', 'New session here')} onClick={() => { setMenu(null); leave(); createNewSession(menu.ws.id); }} />
          <MenuItem label={t('ws_new_session_inherit', 'New session here (inherit workspace background)')} onClick={() => { setMenu(null); leave(); createNewSession(menu.ws.id, true); }} />
          <MenuItem label={t('ws_change_path', 'Change folder…')} onClick={() => { setMenu(null); leave(); onRelocateWorkspace(menu.ws); }} />
          {!menu.ws.is_default && (
            <MenuItem danger label={t('ws_remove', 'Remove workspace')} onClick={() => { setMenu(null); leave(); onRemoveWorkspace(menu.ws); }} />
          )}
        </div>
      )}
    </aside>
  );
}

function MenuItem({ label, danger, onClick }: { label: string; danger?: boolean; onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={`block w-full px-3 py-1.5 text-left text-sm transition hover:bg-surface-hover ${
        danger ? 'text-danger' : ''
      }`}
    >
      {label}
    </button>
  );
}

function SessionItem({
  session,
  active,
  busy,
  onSelect,
  onDelete,
  onRename,
}: {
  session: SessionSummary;
  active: boolean;
  busy: boolean;
  onSelect: () => void;
  onDelete: () => void;
  onRename: (name: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(session.name);

  const commit = () => {
    setEditing(false);
    const name = value.trim() || session.name;
    setValue(name);
    if (name !== session.name) onRename(name);
  };

  return (
    <div
          className={`session-row group flex cursor-pointer items-center gap-2 rounded-xl px-2.5 py-2.5 text-sm transition-all md:py-1.5 ${
        active
          ? 'bg-accent-soft text-accent-soft-foreground shadow-sm shadow-accent/10'
          : 'text-muted hover:bg-surface-hover hover:text-foreground'
      }`}
      onClick={onSelect}
    >
      {busy ? (
        // Same 13px slot as the chat bubble, so nothing shifts when a turn
        // starts or ends — only the icon swaps into a spinning ring.
        <span
          role="status"
          aria-label={t('session_busy', '任务执行中')}
          title={t('session_busy', '任务执行中')}
          className="flex h-[13px] w-[13px] shrink-0 items-center justify-center text-accent"
        >
          <svg
            className="animate-spin"
            width="13"
            height="13"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2.5"
          >
            <path d="M21 12a9 9 0 11-6.219-8.56" strokeLinecap="round" />
          </svg>
        </span>
      ) : (
        <svg
          width="13"
          height="13"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          className={`shrink-0 ${active ? 'text-accent' : ''}`}
        >
          <path d="M21 15a2 2 0 01-2 2H7l-4 4V5a2 2 0 012-2h14a2 2 0 012 2z" />
        </svg>
      )}
      {editing ? (
        <input
          className="min-w-0 flex-1 rounded border border-accent bg-field px-1 text-sm outline-none"
          value={value}
          maxLength={50}
          autoFocus
          onClick={(e) => e.stopPropagation()}
          onChange={(e) => setValue(e.target.value)}
          onBlur={commit}
          onKeyDown={(e) => {
            if (e.key === 'Enter') commit();
            if (e.key === 'Escape') {
              setValue(session.name);
              setEditing(false);
            }
          }}
        />
      ) : (
        <span
          className="min-w-0 flex-1 truncate"
          onDoubleClick={(e) => {
            e.stopPropagation();
            setValue(session.name);
            setEditing(true);
          }}
        >
          {session.name}
        </span>
      )}
      {session.message_count > 0 && !editing && <span className="text-[11px] text-muted">{session.message_count}</span>}
      <button
        type="button"
        className="flex h-5 w-5 items-center justify-center rounded hover-reveal text-muted transition hover:text-danger"
        title={t('settings_memory_delete', 'Delete')}
        onClick={(e) => {
          e.stopPropagation();
          onDelete();
        }}
      >
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
          <line x1="18" y1="6" x2="6" y2="18" />
          <line x1="6" y1="6" x2="18" y2="18" />
        </svg>
      </button>
    </div>
  );
}

export { abbreviateHome };
