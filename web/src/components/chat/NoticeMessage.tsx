import type { ReactNode } from 'react';
import { Markdown } from './Markdown';
import type { NoticeMessage as NoticeMessageType } from '../../types';

export function NoticeMessage({ message }: { message: NoticeMessageType }): ReactNode {
  return (
    <div className="mx-auto w-full max-w-3xl">
      <details className="rounded-2xl border border-separator/60 bg-surface/70 px-3.5 py-2.5 text-xs text-muted shadow-sm">
        <summary className="flex cursor-pointer select-none list-none items-center gap-2 font-medium text-foreground/80">
          <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-accent/15 text-accent">
            ↯
          </span>
          <span className="min-w-0 truncate">{message.title}</span>
          {message.meta && (
            <span className="ml-auto shrink-0 text-[11px] font-normal text-muted">{message.meta}</span>
          )}
        </summary>
        <div className="mt-2 border-t border-separator/50 pt-2 text-[13px] leading-relaxed text-foreground/80">
          <Markdown text={message.text} streaming={false} />
        </div>
      </details>
    </div>
  );
}
