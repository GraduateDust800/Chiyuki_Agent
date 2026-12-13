import { useEffect, useRef, type ReactNode } from 'react';
import { useApp } from '../../store/AppContext';
import { t } from '../../lib/i18n';
import { Markdown } from './Markdown';

export function ThinkingPanel({ open, onClose }: { open: boolean; onClose: () => void }): ReactNode {
  const { messages } = useApp();
  const scrollRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const autoScrollRef = useRef(true);

  let blocks: { step: number; title: string; content: string }[] = [];
  for (let i = messages.length - 1; i >= 0; i--) {
    if (messages[i].kind === 'assistant') {
      blocks = (messages[i] as Extract<typeof messages[number], { kind: 'assistant' }>).thinking.blocks;
      break;
    }
  }

  useEffect(() => {
    autoScrollRef.current = true;
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [open, blocks.length]);

  useEffect(() => {
    const content = contentRef.current;
    const scroller = scrollRef.current;
    if (!content || !scroller) return;
    const observer = new ResizeObserver(() => {
      if (autoScrollRef.current) scroller.scrollTop = scroller.scrollHeight;
    });
    observer.observe(content);
    return () => observer.disconnect();
  }, [open]);

  return (
    <aside
      className={`fixed right-0 top-0 z-[80] flex h-full w-full flex-col border-l border-separator bg-surface shadow-2xl transition-transform duration-300 sm:w-[420px] sm:max-w-[85vw] ${
        open ? 'translate-x-0' : 'translate-x-full'
      }`}
    >
      <div className="flex items-center justify-between border-b border-separator px-4 py-3 pt-[max(0.75rem,env(safe-area-inset-top))]">
        <span className="text-sm font-semibold">{t('thinking_label', 'Thinking')}</span>
        <button
          type="button"
          className="flex h-7 w-7 items-center justify-center rounded-lg text-muted transition hover:bg-surface-hover hover:text-foreground"
          onClick={onClose}
        >
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <line x1="18" y1="6" x2="6" y2="18" />
            <line x1="6" y1="6" x2="18" y2="18" />
          </svg>
        </button>
      </div>
      <div
        ref={scrollRef}
        onScroll={() => {
          const el = scrollRef.current;
          if (!el) return;
          autoScrollRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
        }}
        className="flex-1 overflow-y-auto px-4 py-3"
      >
        <div ref={contentRef}>
          {blocks.length === 0 ? (
            <div className="py-10 text-center text-sm text-muted">{t('thinking_dots', 'Thinking...')}</div>
          ) : (
            blocks.map((block) => (
              <div key={block.step} className="mb-4">
                <div className="mb-1.5 text-xs font-semibold text-accent">
                  {block.title || `${t('step_label', 'Step')} ${block.step}`}
                </div>
                <div className="rounded-xl border border-border bg-background px-3 py-2 text-sm text-muted">
                  <Markdown text={block.content} />
                </div>
              </div>
            ))
          )}
        </div>
      </div>
    </aside>
  );
}
