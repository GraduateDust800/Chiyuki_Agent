import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import type { UserMessage as UserMessageType } from '../../types';
import { FileCard } from './FileCard';
import { Avatar } from './AssistantMessage';
import { MessageActions } from './MessageActions';
import { SelectionCheck } from './SelectionCheck';
import { useApp } from '../../store/AppContext';
import { useIsMobile } from '../../lib/responsive';
import { confirmDialog } from '../../lib/confirm';
import { t } from '../../lib/i18n';

export function UserMessage({
  message,
  turnIndex,
  isLastTurn,
  alwaysShowActions,
  selectionMode = false,
  selected = false,
  onToggleSelect,
}: {
  message: UserMessageType;
  /** Ordinal of this prompt among the user turns (0-based). */
  turnIndex: number;
  /** Editing this turn will not drop later turns. */
  isLastTurn: boolean;
  alwaysShowActions?: boolean;
  /** Multi-select mode: show a checkbox and let the whole row toggle it. */
  selectionMode?: boolean;
  selected?: boolean;
  onToggleSelect?: (id: string) => void;
}): ReactNode {
  const { editMessage, processing } = useApp();
  const isMobile = useIsMobile();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(message.text);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const canEdit = !processing && !!message.text;
  const canSend = !processing && draft.trim().length > 0;

  // Entering multi-select should never leave an inline editor open underneath
  // the click-capturing overlay.
  useEffect(() => {
    if (selectionMode) setEditing(false);
  }, [selectionMode]);

  // Grow with the text, up to roughly eight lines.
  useLayoutEffect(() => {
    const el = textareaRef.current;
    if (!editing || !el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 202)}px`;
  }, [editing, draft]);

  const startEdit = () => {
    if (!canEdit) return;
    setDraft(message.text);
    setEditing(true);
  };

  const submit = async () => {
    const value = draft.trim();
    if (!value || !canSend) return;
    if (!isLastTurn) {
      const ok = await confirmDialog({
        title: t('edit_message', 'Edit message'),
        description: t(
          'edit_drop_confirm',
          'Editing regenerates the reply and removes everything after it. The previous reply is not kept.',
        ),
        confirmLabel: t('btn_confirm', 'Confirm'),
        cancelLabel: t('edit_cancel', 'Cancel'),
        danger: true,
      });
      if (!ok) return;
    }
    editMessage(turnIndex, value);
    setEditing(false);
  };

  return (
    <div
      className={`group relative flex flex-row-reverse gap-3 animate-slide-right ${
        selectionMode
          ? `cursor-pointer rounded-2xl py-1 pl-9 pr-1 transition-colors ${
              selected ? 'bg-accent/10 ring-1 ring-accent/25' : 'hover:bg-surface-hover/60'
            }`
          : ''
      }`}
      onClick={selectionMode ? () => onToggleSelect?.(message.id) : undefined}
      aria-selected={selectionMode ? selected : undefined}
    >
      {selectionMode && (
        <>
          <span className="absolute left-2 top-2.5 z-20 flex h-[18px] w-[18px] items-center justify-center">
            <SelectionCheck selected={selected} />
          </span>
          <span className="absolute inset-0 z-10 rounded-2xl" aria-hidden="true" />
        </>
      )}
      <div className="hidden sm:block">
        <Avatar role="user" />
      </div>
      <div className={`flex min-w-0 max-w-[88%] flex-col items-end gap-2 sm:max-w-[85%] ${editing ? 'w-full' : ''}`}>
        {editing ? (
          <div className="w-full rounded-2xl border border-accent/40 bg-surface p-2 shadow-sm">
            <textarea
              ref={textareaRef}
              autoFocus
              rows={1}
              value={draft}
              disabled={processing}
              aria-label={t('edit_message', 'Edit message')}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.nativeEvent.isComposing) return;
                if (e.key === 'Escape') {
                  e.preventDefault();
                  setEditing(false);
                  return;
                }
                // Desktop keeps the familiar Enter-to-send; on phones Enter
                // inserts a newline and the send button is the only way out.
                if (e.key === 'Enter' && !e.shiftKey && !e.ctrlKey && !e.metaKey && !isMobile) {
                  e.preventDefault();
                  void submit();
                }
              }}
              className="w-full resize-none bg-transparent px-2 py-1.5 text-sm text-foreground outline-none placeholder:text-muted/70"
              placeholder={t('edit_message', 'Edit message')}
            />
            <div className="mt-1 flex items-center justify-end gap-1.5">
              {!isMobile && (
                <span className="mr-auto hidden truncate px-1 text-[11px] text-muted sm:inline">
                  {t('edit_enter_hint', 'Enter to send · Esc to cancel')}
                </span>
              )}
              <button
                type="button"
                onClick={() => setEditing(false)}
                className="rounded-lg px-2.5 py-1.5 text-xs text-muted transition hover:bg-surface-hover hover:text-foreground"
              >
                {t('edit_cancel', 'Cancel')}
              </button>
              <button
                type="button"
                disabled={!canSend}
                onClick={() => void submit()}
                className="rounded-lg bg-accent px-3 py-1.5 text-xs font-medium text-accent-foreground transition hover:brightness-105 disabled:cursor-not-allowed disabled:opacity-40"
              >
                {t('edit_send', 'Send')}
              </button>
            </div>
          </div>
        ) : (
          <>
            {message.text && (
              <div className="whitespace-pre-wrap break-words rounded-2xl rounded-tr-md bg-accent px-3.5 py-2.5 text-sm text-accent-foreground shadow-md shadow-accent/20">
                {message.text}
              </div>
            )}
            {message.attachments.length > 0 && (
              <div className="flex flex-wrap justify-end gap-2">
                {message.attachments.map((att, i) => (
                  <FileCard key={`${att.name}-${i}`} att={att} />
                ))}
              </div>
            )}
            {!selectionMode && (message.text || canEdit) && (
              <MessageActions
                text={message.text}
                variant="user"
                onEdit={canEdit ? startEdit : undefined}
                alwaysVisible={alwaysShowActions}
              />
            )}
          </>
        )}
      </div>
    </div>
  );
}
