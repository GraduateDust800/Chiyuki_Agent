import { useEffect, useState, type ReactNode } from 'react';
import { Button, Modal } from '@heroui/react';
import { useApp } from '../../store/AppContext';
import { t } from '../../lib/i18n';
import type { WorkspaceSummary } from '../../types';

export function DeleteWorkspaceModal({ ws, onClose }: { ws: WorkspaceSummary | null; onClose: () => void }): ReactNode {
  const { deleteWorkspace } = useApp();
  const [alsoSessions, setAlsoSessions] = useState(false);

  useEffect(() => {
    if (ws) setAlsoSessions(false);
  }, [ws]);

  const confirm = () => {
    if (!ws) return;
    deleteWorkspace(ws.id, alsoSessions);
    onClose();
  };

  return (
    <Modal isOpen={!!ws} onOpenChange={(o) => !o && onClose()}>
      <Modal.Backdrop variant="blur">
        <Modal.Container size="sm">
          <Modal.Dialog>
            <Modal.Header>
              <Modal.Heading>{t('ws_remove', 'Remove workspace')}</Modal.Heading>
            </Modal.Header>
            <Modal.Body>
              <p className="text-sm text-muted">
                {t('ws_remove_confirm', 'Remove "{name}" from the workspace list?').replace('{name}', ws?.name || '')}
              </p>
              <label className="mt-3 flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={alsoSessions}
                  onChange={(e) => setAlsoSessions(e.target.checked)}
                  className="h-4 w-4 accent-[var(--accent)]"
                />
                {t('ws_delete_sessions', 'Also delete its sessions')}
              </label>
            </Modal.Body>
            <Modal.Footer>
              <Button variant="secondary" onPress={onClose}>
                {t('btn_cancel', 'Cancel')}
              </Button>
              <Button variant="danger" onPress={confirm}>
                {t('ws_remove', 'Remove')}
              </Button>
            </Modal.Footer>
          </Modal.Dialog>
        </Modal.Container>
      </Modal.Backdrop>
    </Modal>
  );
}
