import { useState, type ReactNode } from 'react';
import { Button } from '@heroui/react';
import { useApp } from '../../store/AppContext';
import { t } from '../../lib/i18n';
import { abbreviateHome } from '../../lib/files';
import { AdminModal, Badge, EmptyState, Field, TextInput, Toggle } from './ui';
import type { WorkspaceSummary } from '../../types';

type DialogState =
  | { kind: 'add' }
  | { kind: 'rename'; ws: WorkspaceSummary }
  | { kind: 'relocate'; ws: WorkspaceSummary }
  | { kind: 'delete'; ws: WorkspaceSummary }
  | null;

export function WorkspacesSection({
  onStatus,
  onOpenWorkspace,
}: {
  onStatus: (msg: string, kind?: string) => void;
  onOpenWorkspace: (workspaceId: string) => void;
}): ReactNode {
  const {
    workspaces,
    homeDir,
    createWorkspace,
    renameWorkspace,
    relocateWorkspace,
    deleteWorkspace,
    createNewSession,
  } = useApp();

  const [dialog, setDialog] = useState<DialogState>(null);
  const [path, setPath] = useState('');
  const [name, setName] = useState('');
  const [deleteSessions, setDeleteSessions] = useState(false);

  const openAdd = () => {
    setPath('');
    setName('');
    setDialog({ kind: 'add' });
  };
  const openRename = (ws: WorkspaceSummary) => {
    setName(ws.name);
    setDialog({ kind: 'rename', ws });
  };
  const openRelocate = (ws: WorkspaceSummary) => {
    setPath(ws.path);
    setDialog({ kind: 'relocate', ws });
  };
  const openDelete = (ws: WorkspaceSummary) => {
    setDeleteSessions(false);
    setDialog({ kind: 'delete', ws });
  };

  const submit = () => {
    if (!dialog) return;
    if (dialog.kind === 'add') {
      if (!path.trim()) return;
      createWorkspace(path.trim(), false);
      onStatus(t('ws_added', '已添加工作区'), 'ok');
    } else if (dialog.kind === 'rename') {
      if (name.trim()) {
        renameWorkspace(dialog.ws.id, name.trim());
        onStatus(t('admin_ws_renamed', '已重命名'), 'ok');
      }
    } else if (dialog.kind === 'relocate') {
      if (path.trim()) {
        relocateWorkspace(dialog.ws.id, path.trim());
        onStatus(t('admin_ws_relocated', '目录已更新'), 'ok');
      }
    } else if (dialog.kind === 'delete') {
      deleteWorkspace(dialog.ws.id, deleteSessions);
      onStatus(t('admin_ws_deleted', '已移除工作区'), 'ok');
    }
    setDialog(null);
  };

  const title =
    dialog?.kind === 'add'
      ? t('add_workspace', '添加工作区')
      : dialog?.kind === 'rename'
        ? t('ws_rename', '重命名工作区')
        : dialog?.kind === 'relocate'
          ? t('ws_change_path', '更改目录')
          : t('ws_remove', '移除工作区');

  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-3 p-3 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-muted">{t('admin_ws_hint', '工作区是会话所属的目录，工具与命令都在其中运行。')}</p>
        <Button size="sm" onPress={openAdd}>
          {t('add_workspace', '添加工作区')}
        </Button>
      </div>

      <div className="overflow-hidden rounded-2xl border border-border bg-surface">
        {workspaces.length === 0 ? (
          <EmptyState text={t('ws_no_sessions', '暂无工作区')} />
        ) : (
        <div className="admin-table-scroll overflow-x-auto">
          <div className="min-w-[720px]">
        <div className="grid grid-cols-[1fr_180px_90px_220px] gap-2 border-b border-separator px-4 py-2 text-[11px] font-semibold uppercase tracking-wide text-muted">
          <span>{t('admin_col_name', '名称')}</span>
          <span>{t('admin_col_path', '路径')}</span>
          <span className="text-right">{t('admin_col_sessions', '会话')}</span>
          <span className="text-right">{t('admin_col_actions', '操作')}</span>
        </div>

          {workspaces.map((ws) => (
            <div
              key={ws.id}
              className="grid grid-cols-[1fr_180px_90px_220px] items-center gap-2 border-b border-separator px-4 py-2 text-sm last:border-0"
            >
              <div className="flex min-w-0 items-center gap-2">
                <span className="truncate font-medium">{ws.name}</span>
                {ws.is_default && <Badge tone="accent">{t('admin_ws_default', '默认')}</Badge>}
                {ws.exists === false && <Badge tone="danger">{t('ws_missing', '目录不存在')}</Badge>}
              </div>
              <span className="truncate font-mono text-[11px] text-muted" title={ws.path}>
                {abbreviateHome(ws.path, homeDir)}
              </span>
              <span className="text-right text-xs text-muted">{ws.session_count}</span>
              <div className="flex justify-end gap-1">
                <Button size="sm" variant="tertiary" onPress={() => { createNewSession(ws.id); onOpenWorkspace(ws.id); }}>
                  {t('ws_new_session', '新建会话')}
                </Button>
                <Button size="sm" variant="tertiary" onPress={() => openRename(ws)}>
                  {t('ws_rename', '重命名')}
                </Button>
                <Button size="sm" variant="tertiary" onPress={() => openRelocate(ws)}>
                  {t('admin_ws_relocate', '改目录')}
                </Button>
                {!ws.is_default && (
                  <Button size="sm" variant="danger-soft" onPress={() => openDelete(ws)}>
                    {t('settings_memory_delete', '删除')}
                  </Button>
                )}
              </div>
            </div>
          ))}
          </div>
        </div>
        )}
      </div>

      <AdminModal
        open={!!dialog}
        title={title}
        size="sm"
        onClose={() => setDialog(null)}
        footer={
          <>
            <Button variant="secondary" onPress={() => setDialog(null)}>
              {t('btn_cancel', '取消')}
            </Button>
            <Button
              variant={dialog?.kind === 'delete' ? 'danger' : 'primary'}
              onPress={submit}
              isDisabled={dialog?.kind === 'rename' ? !name.trim() : dialog?.kind === 'delete' ? false : !path.trim()}
            >
              {dialog?.kind === 'delete' ? t('settings_memory_delete', '删除') : t('btn_confirm', '确定')}
            </Button>
          </>
        }
      >
        {dialog?.kind === 'add' && (
          <Field label={t('admin_ws_path', '目录路径')} hint={t('admin_ws_path_hint', '目录需已存在。')}>
            <TextInput value={path} onChange={setPath} placeholder="/home/user/project" mono />
          </Field>
        )}
        {dialog?.kind === 'rename' && (
          <Field label={t('admin_col_name', '名称')}>
            <TextInput value={name} onChange={setName} />
          </Field>
        )}
        {dialog?.kind === 'relocate' && (
          <Field label={t('admin_ws_path', '目录路径')}>
            <TextInput value={path} onChange={setPath} mono />
          </Field>
        )}
        {dialog?.kind === 'delete' && (
          <div className="flex flex-col gap-3">
            <p className="text-sm text-muted">
              {t('ws_remove_confirm', '将「{name}」从工作区列表移除？').replace('{name}', dialog.ws.name)}
            </p>
            <Toggle
              checked={deleteSessions}
              onChange={setDeleteSessions}
              label={t('ws_delete_sessions', '同时删除其会话')}
            />
          </div>
        )}
      </AdminModal>
    </div>
  );
}
