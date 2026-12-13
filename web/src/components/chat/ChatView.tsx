import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useApp } from '../../store/AppContext';
import { UserMessage } from './UserMessage';
import { AssistantMessage } from './AssistantMessage';
import { NoticeMessage } from './NoticeMessage';
import { WelcomeScreen } from './WelcomeScreen';
import { SelectionToolbar } from './SelectionToolbar';
import type { UserMessage as UserMessageType } from '../../types';
import { isTodoTool } from '../../lib/todo';
import { CompanionPanel } from './CompanionPanel';
import { t } from '../../lib/i18n';
import { showToast } from '../../lib/toast';
import { writeClipboard } from '../../lib/clipboard';
import { buildTranscript, collectTranscript, writeTranscriptFile } from '../../lib/transcript';
import type { TranscriptFormat } from '../../lib/transcript';

export function ChatView({
  onOpenWorkspacePicker,
  selectionMode = false,
  onExitSelection,
}: {
  onOpenWorkspacePicker: () => void;
  selectionMode?: boolean;
  onExitSelection?: () => void;
}): ReactNode {
  const { messages } = useApp();
  const scrollRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const autoScrollRef = useRef(true);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(() => new Set());

  const selectableIds = useMemo(
    () => messages.filter((msg) => msg.kind !== 'notice').map((msg) => msg.id),
    [messages],
  );
  const allSelected = selectableIds.length > 0 && selectableIds.every((id) => selectedIds.has(id));

  // Drop ids that disappeared (session switch, history reload) and clear the
  // whole selection as soon as multi-select is left.
  useEffect(() => {
    setSelectedIds((prev) => {
      if (!selectionMode) return prev.size ? new Set<string>() : prev;
      const valid = new Set(selectableIds);
      let changed = false;
      const next = new Set<string>();
      prev.forEach((id) => {
        if (valid.has(id)) next.add(id);
        else changed = true;
      });
      return changed ? next : prev;
    });
  }, [selectableIds, selectionMode]);

  const toggleSelect = useCallback((id: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);

  const toggleSelectAll = useCallback(() => {
    setSelectedIds((prev) => {
      const every = selectableIds.length > 0 && selectableIds.every((id) => prev.has(id));
      return every ? new Set<string>() : new Set(selectableIds);
    });
  }, [selectableIds]);

  const copySelected = useCallback(async () => {
    const entries = collectTranscript(messages, selectedIds);
    if (!entries.length) return;
    await writeClipboard(buildTranscript(entries, 'markdown'));
    showToast(t('selection_copy_done', 'Copied to clipboard'), 'success');
  }, [messages, selectedIds]);

  const exportSelected = useCallback(
    (format: TranscriptFormat, scope: 'selected' | 'all') => {
      const entries = collectTranscript(messages, scope === 'selected' ? selectedIds : null);
      if (!entries.length) return;
      writeTranscriptFile(entries, format);
      showToast(t('selection_export_done', 'Exported'), 'success');
    },
    [messages, selectedIds],
  );

  // Escape leaves multi-select (the global handler also exists for the panel,
  // so this only adds the selection-specific behaviour).
  useEffect(() => {
    if (!selectionMode) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      onExitSelection?.();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [selectionMode, onExitSelection]);

  // Tool results are folded by default; only the newest one is expanded. Todo
  // tools render as their own card and manage their own state, so they never
  // claim the "newest tool" slot.
  const latestToolId = useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      const msg = messages[i];
      if (msg.kind !== 'assistant') continue;
      for (let j = msg.parts.length - 1; j >= 0; j -= 1) {
        const part = msg.parts[j];
        if (part.type !== 'tool') continue;
        return isTodoTool(part.name) ? null : part.id;
      }
    }
    return null;
  }, [messages]);

  const scrollToBottom = () => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  };

  // The visual viewport shrinks when the soft keyboard opens; follow it so the
  // newest lines stay visible instead of being pushed under the keyboard.
  useEffect(() => {
    const vv = window.visualViewport;
    if (!vv) return;
    const onResize = () => {
      if (autoScrollRef.current) scrollToBottom();
    };
    vv.addEventListener('resize', onResize);
    return () => vv.removeEventListener('resize', onResize);
  }, []);

  const handleScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    autoScrollRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 120;
  };

  useEffect(() => {
    if (autoScrollRef.current) scrollToBottom();
  }, [messages]);

  // The typewriter reveals text without changing the messages array, so watch
  // the rendered content (size *and* text mutations) to keep following the stream.
  useEffect(() => {
    const content = contentRef.current;
    const scroller = scrollRef.current;
    if (!content || !scroller) return;
    const scroll = () => {
      if (autoScrollRef.current) scroller.scrollTop = scroller.scrollHeight;
    };
    const resizeObserver = new ResizeObserver(scroll);
    resizeObserver.observe(content);
    const mutationObserver = new MutationObserver(scroll);
    mutationObserver.observe(content, {
      childList: true,
      subtree: true,
      characterData: true,
    });
    return () => {
      resizeObserver.disconnect();
      mutationObserver.disconnect();
    };
  }, [messages.length === 0]);

  // Turns are addressed by their ordinal: ``turnIndex`` for user prompts and
  // ``assistantIndex`` for replies (the server keeps versions per reply).
  const totalTurns = messages.reduce((n, m) => (m.kind === 'user' ? n + 1 : n), 0);
  const lastTurnIndex = totalTurns - 1;
  let turnSeen = 0;
  let assistantSeen = 0;
  let lastUserTurn = -1;
  let lastUserText: string | undefined;

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div ref={scrollRef} onScroll={handleScroll} className="messages-scroll min-h-0 flex-1 overflow-y-auto overscroll-contain px-3 py-4 sm:px-4 sm:py-6">
        <div className="mx-auto w-full max-w-3xl"><CompanionPanel /></div>
        {messages.length === 0 ? (
          <WelcomeScreen onOpenWorkspacePicker={onOpenWorkspacePicker} />
        ) : (
          <div ref={contentRef} className="mx-auto flex w-full max-w-3xl flex-col gap-5 sm:gap-7">
            {messages.map((msg, i) => {
              if (msg.kind === 'user') {
                const turnIndex = turnSeen;
                turnSeen += 1;
                lastUserTurn = turnIndex;
                lastUserText = (msg as UserMessageType).text;
                return (
                  <UserMessage
                    key={msg.id}
                    message={msg}
                    turnIndex={turnIndex}
                    isLastTurn={turnIndex === lastTurnIndex}
                    alwaysShowActions={i === messages.length - 1}
                    selectionMode={selectionMode}
                    selected={selectedIds.has(msg.id)}
                    onToggleSelect={toggleSelect}
                  />
                );
              }
              if (msg.kind === 'notice') {
                return <NoticeMessage key={msg.id} message={msg} />;
              }
              const assistantIndex = assistantSeen;
              assistantSeen += 1;
              return (
                <AssistantMessage
                  key={msg.id}
                  message={msg}
                  isLast={i === messages.length - 1}
                  latestToolId={latestToolId}
                  promptText={lastUserText}
                  turnIndex={lastUserTurn}
                  assistantIndex={assistantIndex}
                  selectionMode={selectionMode}
                  selected={selectedIds.has(msg.id)}
                  onToggleSelect={toggleSelect}
                />
              );
            })}
          </div>
        )}
      </div>
      {selectionMode && (
        <SelectionToolbar
          selectedCount={selectedIds.size}
          totalCount={selectableIds.length}
          allSelected={allSelected}
          onToggleAll={toggleSelectAll}
          onCopy={() => void copySelected()}
          onExport={exportSelected}
          onExit={() => onExitSelection?.()}
        />
      )}
    </div>
  );
}
