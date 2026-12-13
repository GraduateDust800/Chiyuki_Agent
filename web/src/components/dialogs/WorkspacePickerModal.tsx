import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { Button, Modal, ScrollShadow, Spinner, Switch } from '@heroui/react';
import { useApp } from '../../store/AppContext';
import { t } from '../../lib/i18n';
import { abbreviateHome } from '../../lib/files';

const RECENTS_KEY = 'chiyuki.recentWorkspaces';

interface Entry {
  name: string;
  path: string;
  is_symlink: boolean;
}

export function WorkspacePickerModal({
  open,
  workspaceId,
  onClose,
}: {
  open: boolean;
  workspaceId: string | null;
  onClose: () => void;
}): ReactNode {
  const { workspaces, createWorkspace, relocateWorkspace, homeDir, setHomeDir } = useApp();
  const ws = workspaceId ? workspaces.find((w) => w.id === workspaceId) || null : null;

  const [path, setPath] = useState('');
  const [input, setInput] = useState('');
  const [entries, setEntries] = useState<Entry[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [showHidden, setShowHidden] = useState(false);

  const loadRecents = (): string[] => {
    try {
      const raw = localStorage.getItem(RECENTS_KEY);
      const parsed = raw ? JSON.parse(raw) : [];
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  };

  const rememberRecent = (p: string) => {
    if (!p) return;
    const list = loadRecents().filter((x) => x !== p);
    list.unshift(p);
    try {
      localStorage.setItem(RECENTS_KEY, JSON.stringify(list.slice(0, 8)));
    } catch {
      /* ignore */
    }
  };

  const browseTo = useCallback(
    async (target?: string) => {
      setLoading(true);
      setError('');
      let url = '/api/fs/dirs?';
      if (target) url += `path=${encodeURIComponent(target)}&`;
      if (showHidden) url += 'show_hidden=true';
      try {
        const res = await fetch(url);
        const data = await res.json();
        if (!data.success) {
          setError(data.error || t('picker_error', 'Cannot open this folder'));
          if (data.path && data.path !== target) browseTo(data.path);
          return;
        }
        setPath(data.path);
        setInput(data.path);
        setEntries(data.entries || []);
        if (data.home) setHomeDir(data.home);
      } catch (e) {
        setError(String(e));
      } finally {
        setLoading(false);
      }
    },
    [showHidden, setHomeDir],
  );

  useEffect(() => {
    if (!open) return;
    setShowHidden(false);
    browseTo(ws ? ws.path : undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, workspaceId]);

  const confirm = () => {
    if (!path) return;
    rememberRecent(path);
    if (workspaceId) relocateWorkspace(workspaceId, path);
    else createWorkspace(path, true);
    onClose();
  };

  const recents = loadRecents().filter((p) => p !== path);

  return (
    <Modal isOpen={open} onOpenChange={(o) => !o && onClose()}>
      <Modal.Backdrop variant="blur">
        <Modal.Container size="lg">
          <Modal.Dialog>
            <Modal.Header>
              <Modal.Heading>{workspaceId ? t('ws_change_path', 'Change folder') : t('add_workspace', 'Add workspace')}</Modal.Heading>
            </Modal.Header>
            <Modal.Body>
              <div className="flex gap-2">
                <input
                  className="min-w-0 flex-1 rounded-lg border border-border bg-field px-3 py-2 text-sm outline-none focus:border-accent"
                  value={input}
                  spellCheck={false}
                  placeholder="/path/to/project"
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') browseTo(input.trim());
                  }}
                />
                <Button variant="secondary" onPress={() => browseTo(input.trim())}>
                  {t('picker_go', 'Go')}
                </Button>
              </div>

              <div className="mt-2 flex items-center gap-2">
                <Button size="sm" variant="tertiary" onPress={() => browseTo(path + '/..')}>
                  {t('picker_up', 'Up')}
                </Button>
                <Button size="sm" variant="tertiary" onPress={() => browseTo('~')}>
                  {t('picker_home', 'Home')}
                </Button>
                <div className="ml-auto">
                  <Switch isSelected={showHidden} size="sm" onChange={setShowHidden}>
                    <Switch.Content>
                      <Switch.Control>
                        <Switch.Thumb />
                      </Switch.Control>
                      {t('picker_show_hidden', 'Hidden')}
                    </Switch.Content>
                  </Switch>
                </div>
              </div>

              {recents.length > 0 && (
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {recents.map((p) => (
                    <button
                      key={p}
                      type="button"
                      title={p}
                      className="max-w-[220px] truncate rounded-lg border border-border px-2 py-1 text-[11px] text-muted transition hover:bg-surface-hover"
                      onClick={() => browseTo(p)}
                    >
                      {abbreviateHome(p, homeDir)}
                    </button>
                  ))}
                </div>
              )}

              <ScrollShadow className="mt-2 h-[45dvh] overflow-y-auto rounded-xl border border-border sm:h-64" hideScrollBar>
                {loading ? (
                  <div className="flex h-full items-center justify-center">
                    <Spinner />
                  </div>
                ) : entries.length === 0 ? (
                  <div className="flex h-full items-center justify-center text-sm text-muted">
                    {t('picker_empty', 'No sub-folders here')}
                  </div>
                ) : (
                  entries.map((entry) => (
                    <button
                      key={entry.path}
                      type="button"
                      className="flex w-full items-center gap-2 px-3 py-1.5 text-left text-sm transition hover:bg-surface-hover"
                      onClick={() => browseTo(entry.path)}
                    >
                      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="shrink-0 text-accent">
                        <path d="M22 19a2 2 0 01-2 2H4a2 2 0 01-2-2V5a2 2 0 012-2h5l2 3h9a2 2 0 012 2z" />
                      </svg>
                      <span className="truncate">{entry.name}</span>
                    </button>
                  ))
                )}
              </ScrollShadow>

              {error && <div className="mt-2 text-xs text-danger">{error}</div>}
            </Modal.Body>
            <Modal.Footer>
              <Button variant="secondary" onPress={onClose}>
                {t('btn_cancel', 'Cancel')}
              </Button>
              <Button onPress={confirm} isDisabled={!path}>
                {t('picker_use_folder', 'Use this folder')}
              </Button>
            </Modal.Footer>
          </Modal.Dialog>
        </Modal.Container>
      </Modal.Backdrop>
    </Modal>
  );
}
