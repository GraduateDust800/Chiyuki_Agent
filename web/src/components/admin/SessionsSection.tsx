import { useMemo, useState, type ReactNode } from 'react';
import { Button } from '@heroui/react';
import { useApp } from '../../store/AppContext';
import { socket } from '../../lib/socket';
import { t } from '../../lib/i18n';
import { confirmDialog } from '../../lib/confirm';
import { EmptyState } from './ui';
import type { SessionSummary } from '../../types';

function formatTime(iso?: string): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso;
  return d.toLocaleString();
}

export function SessionsSection({
  onStatus,
  onOpenSession,
}: {
  onStatus: (msg: string, kind?: string) => void;
  onOpenSession: (sessionId: string) => void;
}): ReactNode {
  const {
    sessions,
    workspaces,
    currentSessionId,
    switchToSession,
    createNewSession,
    deleteSession,
    renameSession,
    clearCurrentHistory,
  } = useApp();

  const [query, setQuery] = useState('');
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState('');

  const workspaceName = (id: string | null) =>
    workspaces.find((w) => w.id === id)?.name || t('ws_ungrouped', '未分组');

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return sessions;
    return sessions.filter(
      (s) => s.name.toLowerCase().includes(q) || workspaceName(s.workspace_id).toLowerCase().includes(q),
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessions, workspaces, query]);

  const commitRename = (s: SessionSummary) => {
    const name = draft.trim();
    setEditing(null);
    if (name && name !== s.name) {
      renameSession(s.id, name);
      onStatus(t('session_renamed', '会话已重命名'), 'ok');
    }
  };

  const clear = async (s: SessionSummary) => {
    const ok = await confirmDialog({
      title: t('admin_session_clear', '清空会话'),
      description: t('admin_session_clear_confirm', '清空「{name}」的全部对话历史？此操作无法撤销。').replace(
        '{name}',
        s.name,
      ),
      confirmLabel: t('admin_session_clear', '清空'),
      danger: true,
    });
    if (!ok) return;
    if (s.id === currentSessionId) {
      clearCurrentHistory();
    } else {
      socket.emit('clear_history', { session_id: s.id });
    }
    onStatus(t('admin_session_cleared', '已清空'), 'ok');
  };

  const remove = async (s: SessionSummary) => {
    const ok = await confirmDialog({
      title: t('delete_session_title', '删除会话'),
      description: t('delete_session_confirm', '删除此会话？此操作无法撤销。'),
      confirmLabel: t('settings_memory_delete', '删除'),
      danger: true,
    });
    if (!ok) return;
    deleteSession(s.id);
    onStatus(t('admin_session_deleted', '已删除'), 'ok');
  };

  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-3 p-3 sm:p-5">
      <div className="flex flex-wrap items-center gap-2">
        <input
          className="min-w-0 flex-1 rounded-lg border border-border bg-field px-3 py-2 text-sm outline-none focus:border-accent"
          value={query}
          placeholder={t('admin_session_search', '搜索会话…')}
          onChange={(e) => setQuery(e.target.value)}
        />
        <Button size="sm" onPress={() => createNewSession()}>
          {t('admin_session_new', '新建会话')}
        </Button>
      </div>

      <div className="overflow-hidden rounded-2xl border border-border bg-surface">
        {filtered.length === 0 ? (
          <EmptyState text={t('admin_session_empty', '暂无会话')} />
        ) : (
        <div className="admin-table-scroll overflow-x-auto">
          <div className="min-w-[760px]">
        <div className="grid grid-cols-[1fr_150px_90px_170px_240px] gap-2 border-b border-separator px-4 py-2 text-[11px] font-semibold uppercase tracking-wide text-muted">
          <span>{t('admin_col_name', '名称')}</span>
          <span>{t('admin_col_workspace', '工作区')}</span>
          <span className="text-right">{t('admin_col_messages', '消息')}</span>
          <span>{t('admin_col_updated', '更新时间')}</span>
          <span className="text-right">{t('admin_col_actions', '操作')}</span>
        </div>

          {filtered.map((s) => (
            <div
              key={s.id}
              className={`grid grid-cols-[1fr_150px_90px_170px_240px] items-center gap-2 border-b border-separator px-4 py-2 text-sm last:border-0 ${
                s.id === currentSessionId ? 'bg-accent-soft/40' : ''
              }`}
            >
              <div className="flex min-w-0 items-center gap-2">
                {s.id === currentSessionId && <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-accent" />}
                {s.running && (
                  <span
                    role="status"
                    title={t('session_busy', '任务执行中')}
                    aria-label={t('session_busy', '任务执行中')}
                    className="flex h-3 w-3 shrink-0 items-center justify-center text-accent"
                  >
                    <svg className="animate-spin" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
                      <path d="M21 12a9 9 0 11-6.219-8.56" strokeLinecap="round" />
                    </svg>
                  </span>
                )}
                {editing === s.id ? (
                  <input
                    autoFocus
                    value={draft}
                    maxLength={80}
                    className="min-w-0 flex-1 rounded border border-accent bg-field px-1.5 py-0.5 text-sm outline-none"
                    onChange={(e) => setDraft(e.target.value)}
                    onBlur={() => commitRename(s)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') commitRename(s);
                      if (e.key === 'Escape') setEditing(null);
                    }}
                  />
                ) : (
                  <span
                    className="truncate"
                    title={t('admin_session_rename_hint', '双击重命名')}
                    onDoubleClick={() => {
                      setEditing(s.id);
                      setDraft(s.name);
                    }}
                  >
                    {s.name}
                  </span>
                )}
              </div>
              <span className="truncate text-xs text-muted">{workspaceName(s.workspace_id)}</span>
              <span className="text-right text-xs text-muted">{s.message_count}</span>
              <span className="truncate text-xs text-muted">{formatTime(s.updated_at)}</span>
              <div className="flex justify-end gap-1">
                <Button size="sm" variant="secondary" onPress={() => { switchToSession(s.id); onOpenSession(s.id); }}>
                  {t('admin_session_open', '打开')}
                </Button>
                <Button size="sm" variant="tertiary" onPress={() => clear(s)}>
                  {t('admin_session_clear', '清空')}
                </Button>
                <Button size="sm" variant="danger-soft" onPress={() => remove(s)}>
                  {t('settings_memory_delete', '删除')}
                </Button>
              </div>
            </div>
          ))}
          </div>
        </div>
        )}
      </div>
    </div>
  );
}
