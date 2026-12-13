import { useEffect, useState, type ReactNode } from 'react';
import { Button, Modal } from '@heroui/react';
import { useApp } from '../../store/AppContext';
import { t } from '../../lib/i18n';
import type { WorkspaceSummary } from '../../types';

export function RenameWorkspaceModal({ ws, onClose }: { ws: WorkspaceSummary | null; onClose: () => void }): ReactNode {
  const { renameWorkspace } = useApp();
  const [name, setName] = useState('');

  useEffect(() => {
    if (ws) setName(ws.name);
  }, [ws]);

  const confirm = () => {
    if (!ws || !name.trim()) return;
    renameWorkspace(ws.id, name.trim());
    onClose();
  };

  return (
    <Modal isOpen={!!ws} onOpenChange={(o) => !o && onClose()}>
      <Modal.Backdrop variant="blur">
        <Modal.Container size="sm">
          <Modal.Dialog>
            <Modal.Header>
              <Modal.Heading>{t('ws_rename', 'Rename workspace')}</Modal.Heading>
            </Modal.Header>
            <Modal.Body>
              <p className="mb-2 break-all text-xs text-muted">{ws?.path}</p>
              <input
                autoFocus
                className="w-full rounded-lg border border-border bg-field px-3 py-2 text-sm outline-none focus:border-accent"
                value={name}
                spellCheck={false}
                onChange={(e) => setName(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') confirm();
                }}
              />
            </Modal.Body>
            <Modal.Footer>
              <Button variant="secondary" onPress={onClose}>
                {t('btn_cancel', 'Cancel')}
              </Button>
              <Button isDisabled={!name.trim()} onPress={confirm}>
                OK
              </Button>
            </Modal.Footer>
          </Modal.Dialog>
        </Modal.Container>
      </Modal.Backdrop>
    </Modal>
  );
}
