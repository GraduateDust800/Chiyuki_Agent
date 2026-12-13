import { useEffect, useState, type ReactNode } from 'react';
import { AlertDialog, Button } from '@heroui/react';
import { t } from '../lib/i18n';
import {
  getConfirmQueue,
  settleConfirm,
  subscribeConfirm,
  type ConfirmRequest,
} from '../lib/confirm';

export function ConfirmHost(): ReactNode {
  const [queue, setQueue] = useState<ConfirmRequest[]>(getConfirmQueue());

  useEffect(() => subscribeConfirm(() => setQueue(getConfirmQueue())), []);

  const req = queue[0] || null;

  return (
    <AlertDialog
      isOpen={!!req}
      onOpenChange={(open) => {
        if (!open && req) settleConfirm(req.id, false);
      }}
    >
      <AlertDialog.Backdrop variant="blur">
        <AlertDialog.Container size="sm">
          <AlertDialog.Dialog className="max-w-md">
            {req && (
              <>
                <AlertDialog.Header className="items-start gap-3">
                  <AlertDialog.Icon status={req.danger ? 'danger' : 'accent'} className="mt-0.5" />
                  <AlertDialog.Heading className="text-base font-semibold">
                    {req.title || t('confirm_title', 'Are you sure?')}
                  </AlertDialog.Heading>
                </AlertDialog.Header>
                {req.description && (
                  <AlertDialog.Body className="text-sm leading-relaxed text-muted">
                    {req.description}
                  </AlertDialog.Body>
                )}
                <AlertDialog.Footer className="mt-1 flex justify-end gap-2">
                  <Button variant="secondary" onPress={() => settleConfirm(req.id, false)}>
                    {req.cancelLabel || t('btn_cancel', 'Cancel')}
                  </Button>
                  <Button
                    variant={req.danger ? 'danger' : 'primary'}
                    onPress={() => settleConfirm(req.id, true)}
                  >
                    {req.confirmLabel || t('btn_confirm', 'Confirm')}
                  </Button>
                </AlertDialog.Footer>
              </>
            )}
          </AlertDialog.Dialog>
        </AlertDialog.Container>
      </AlertDialog.Backdrop>
    </AlertDialog>
  );
}
