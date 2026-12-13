import type { ReactNode } from 'react';
import { Fragment, useMemo, useState } from 'react';
import { useApp } from '../../store/AppContext';
import { useAuth } from '../../store/AuthContext';
import { t } from '../../lib/i18n';
import { getAvatar } from '../../lib/config';
import { avatarUrl } from '../../lib/auth';
import type { AssistantMessage as AssistantMessageType, MessagePart } from '../../types';
import { attachmentsFromParts, mergeAttachments } from '../../lib/attachments';
import { richSegmentsToText } from '../../lib/richblocks';
import { Markdown } from './Markdown';
import { SentAttachments } from './SentAttachments';
import { ToolCallCard } from './ToolCallCard';
import { TodoCard } from './TodoCard';
import { AskCard } from './AskCard';
import { StickerBubble } from './StickerBubble';
import { MessageActions } from './MessageActions';
import { SelectionCheck } from './SelectionCheck';
import { SpeakButton } from './SpeakButton';
import { BranchSwitcher } from './BranchSwitcher';
import { isTodoTool } from '../../lib/todo';
import { confirmDialog } from '../../lib/confirm';
import { foldSummary, planFold } from '../../lib/messageFold';

function Avatar({ role }: { role: 'ai' | 'user' }): ReactNode {
  const cfg = getAvatar(role);
  const { account } = useAuth();
  // A user's own uploaded avatar wins over the legacy global ``avatar.user``;
  // the config value still acts as the default for accounts without one.
  const accountAvatar = role === 'user' ? avatarUrl(account) : '';
  const src = accountAvatar || (cfg.type === 'image' ? cfg.value : '');
  return (
    <div className="flex h-8 w-8 shrink-0 items-center justify-center overflow-hidden rounded-full bg-accent/15 text-xs font-semibold text-accent ring-1 ring-accent/20">
      {src ? <img src={src} alt={role} className="h-full w-full object-cover" /> : cfg.value}
    </div>
  );
}

export { Avatar };

export function AssistantMessage({
  message,
  isLast = false,
  latestToolId = null,
  promptText,
  turnIndex = -1,
  assistantIndex = -1,
  selectionMode = false,
  selected = false,
  onToggleSelect,
}: {
  message: AssistantMessageType;
  isLast?: boolean;
  /** Only this tool part auto-expands; older results stay folded. */
  latestToolId?: string | null;
  promptText?: string;
  /** Ordinal of the prompt this reply answers (for regenerate / edit). */
  turnIndex?: number;
  /** Ordinal of this reply among assistant messages (for version switching). */
  assistantIndex?: number;
  /** Multi-select mode: show a checkbox and let the whole row toggle it. */
  selectionMode?: boolean;
  selected?: boolean;
  onToggleSelect?: (id: string) => void;
}): ReactNode {
  const { openPanel, processing, regenerateTurn, selectVersion, continueTurn, currentSessionId } = useApp();
  const { thinking } = message;
  const showThinking = thinking.active || thinking.blocks.length > 0;
  const latestBlock = thinking.blocks[thinking.blocks.length - 1];
  const label = thinking.active
    ? latestBlock?.title
      ? t('thinking_with_title', 'Thinking · {title}').replace('{title}', latestBlock.title)
      : t('thinking_with_step', 'Thinking · step {step}').replace('{step}', String(latestBlock?.step ?? 1))
    : t('thought_for', 'Thought for {time}s').replace('{time}', (thinking.elapsedMs / 1000).toFixed(1));

  const rawAnswer = message.parts
    .filter((p): p is Extract<MessagePart, { type: 'answer' }> => p.type === 'answer')
    .map((p) => p.text)
    .join('\n\n')
    .trim();
  // Copy / export should read like a normal reply, not like a pair of fences.
  const answerText = useMemo(() => richSegmentsToText(rawAnswer), [rawAnswer]);
  const lastPartId = message.parts.length ? message.parts[message.parts.length - 1].id : null;
  // Files delivered by tools are appended to the bubble automatically: the
  // tool result only carries metadata, so the model never has to echo a link.
  const sentFiles = useMemo(
    () => mergeAttachments(message.attachments, attachmentsFromParts(message.parts)),
    [message.attachments, message.parts],
  );

  // Tool history folds behind a compact summary while the turn is still
  // streaming. Every update re-plans: the current answer/tool stays mounted in
  // the tail fragment, older steps keep accumulating in the folded group. The
  // tail fragment keeps a stable key so the typewriter is never remounted.
  const fold = useMemo(() => planFold(message.parts), [message.parts]);
  const [historyOpen, setHistoryOpen] = useState(false);
  const tailStart = fold ? fold.tailStart : 0;
  const foldLabel = fold ? foldSummary(fold) : '';

  const renderPart = (part: MessagePart, index: number): ReactNode => {
    if (part.type === 'answer') {
      if (!part.text && message.done) return null;
      // Split bubbles are siblings; give consecutive answers a little
      // breathing room without doubling the margins of tool cards.
      const afterAnswer =
        index > 0 && message.parts[index - 1]?.type === 'answer' ? 'mt-3' : '';
      return (
        <div key={part.id} className={`rounded-2xl rounded-tl-md border border-separator/60 bg-surface px-3.5 py-2.5 text-sm shadow-sm ${afterAnswer}`}>
          <Markdown
            text={part.text}
            rich
            streaming={!message.done && !message.restored}
            cursor={part.id === lastPartId}
          />
        </div>
      );
    }
    if (part.type === 'sticker') {
      // Identify this bubble deterministically so the server can pin the
      // sticker it resolved once: session + reply + ordinal + keyword. The
      // reply ordinal is unique within a session and survives reloads, so the
      // same bubble keeps asking for the same (already pinned) image.
      // ``index`` is the position in the full parts array (folded parts still
      // count), so the ordinal does not change when history is folded.
      const stickerOrdinal = message.parts
        .slice(0, index)
        .filter((candidate) => candidate.type === 'sticker').length;
      const pinKey =
        currentSessionId && assistantIndex >= 0
          ? `${currentSessionId}:${assistantIndex}:${stickerOrdinal}:${part.query}`
          : undefined;
      return <StickerBubble key={part.id} query={part.query} pinKey={pinKey} />;
    }
    if (part.type === 'tool') {
      return isTodoTool(part.name) ? (
        <TodoCard key={part.id} tool={part} />
      ) : (
        <ToolCallCard key={part.id} tool={part} autoOpen={part.id === latestToolId} />
      );
    }
    return <AskCard key={part.id} ask={part} />;
  };

  return (
    <div
      className={`group relative flex gap-3 animate-slide-left ${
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
      <Avatar role="ai" />
      <div className="min-w-0 flex-1">
        {showThinking && (
          <button
            type="button"
            className="mb-1 flex items-center gap-2 rounded-lg px-2 py-1 text-xs text-muted transition hover:bg-surface-hover"
            onClick={openPanel}
          >
            {thinking.active ? (
              <span className="thinking-dots flex items-center gap-1 text-warning">
                <span />
                <span />
                <span />
              </span>
            ) : (
              <span className="text-success">
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
                  <polyline points="20 6 9 17 4 12" />
                </svg>
              </span>
            )}
            <span className="min-w-0 truncate">{label}</span>
          </button>
        )}

        {!message.done && !message.parts.some((part) => part.type === 'answer' || part.type === 'sticker') && (
          <div className="flex items-center gap-2 rounded-2xl rounded-tl-md border border-separator/60 bg-surface px-3.5 py-2.5 text-sm text-muted">
            <span className="thinking-dots flex items-center gap-1">
              <span />
              <span />
              <span />
            </span>
            <span>{t('generating_reply', '正在生成…')}</span>
          </div>
        )}

        {fold && (
          <button
            key="fold-toggle"
            type="button"
            onClick={(event) => {
              event.stopPropagation();
              setHistoryOpen((value) => !value);
            }}
            aria-expanded={historyOpen}
            aria-label={
              historyOpen
                ? t('message_fold_collapse', 'Collapse history')
                : t('message_fold_expand', 'Expand history')
            }
            title={foldLabel}
            className="my-2 flex w-fit max-w-full items-center gap-2 rounded-full border border-separator/70 bg-surface/80 px-3 py-1 text-xs text-muted shadow-sm transition hover:border-accent/40 hover:bg-surface-hover hover:text-foreground"
          >
            <span className="flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-default text-[13px] font-medium leading-none">
              {historyOpen ? '−' : '+'}
            </span>
            <span className="min-w-0 truncate">{foldLabel}</span>
          </button>
        )}

        {fold && historyOpen && (
          <Fragment key="fold-history">
            {message.parts.slice(0, tailStart).map((part, index) => renderPart(part, index))}
          </Fragment>
        )}

        <Fragment key="fold-tail">
          {message.parts.slice(tailStart).map((part, offset) =>
            renderPart(part, tailStart + offset),
          )}
        </Fragment>

        <SentAttachments attachments={sentFiles} />

        {!selectionMode && message.interrupted && (
          <button
            type="button"
            onClick={continueTurn}
            disabled={processing}
            className="mt-2 inline-flex items-center gap-1.5 rounded-xl border border-accent/40 bg-accent-soft px-3 py-1.5 text-xs font-medium text-accent-soft-foreground transition hover:brightness-105 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor">
              <polygon points="6 4 20 12 6 20 6 4" />
            </svg>
            {t('continue_generation', 'Continue')}
          </button>
        )}

        {!selectionMode && message.done && (answerText || (message.versionCount ?? 0) > 1) && (
          <div className="mt-1 flex flex-wrap items-center gap-2">
            <SpeakButton text={answerText} />
            <BranchSwitcher
              count={message.versionCount}
              index={message.versionIndex}
              disabled={processing}
              onSelect={(index) => {
                if (assistantIndex >= 0) selectVersion(assistantIndex, index);
              }}
            />
            <MessageActions
              text={answerText}
              canRegenerate={!processing && !message.interrupted && turnIndex >= 0}
              onRegenerate={() => {
                void (async () => {
                  if (!isLast) {
                    const ok = await confirmDialog({
                      title: t('regenerate', 'Regenerate'),
                      description: t(
                        'regenerate_drop_confirm',
                        'Regenerating removes everything after this reply.',
                      ),
                      confirmLabel: t('btn_confirm', 'Confirm'),
                      cancelLabel: t('edit_cancel', 'Cancel'),
                      danger: true,
                    });
                    if (!ok) return;
                  }
                  regenerateTurn(turnIndex);
                })();
              }}
              promptText={promptText}
              alwaysVisible={isLast}
            />
          </div>
        )}
      </div>
    </div>
  );
}
