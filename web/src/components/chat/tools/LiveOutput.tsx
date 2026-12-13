import { useEffect, useRef, type ReactNode } from 'react';
import { t } from '../../../lib/i18n';
import { getStreamingLimit } from '../../../lib/config';

/**
 * Live output of a tool that is still running (``execute_shell`` with
 * ``live_output: true``).
 *
 * The point is to watch the command work: a system upgrade, a build, a long
 * script. It therefore behaves like ``tail -f`` — new text appends at the
 * bottom, the view stays pinned there, and scrolling up by hand pauses the
 * pin so a burst of output cannot yank the transcript around.
 *
 * The render limit is read from ``streaming_limits.live_output`` in the Web
 * config; ``0`` means unlimited (the browser will render the whole buffer).
 */
const MAX_RENDER = getStreamingLimit('live_output', 12_000);

function charLabel(count: number): string {
  return t('tool_args_streaming_chars', '{n} chars').replace('{n}', String(count));
}

/** Carriage returns rewrite a line in a terminal; here each becomes a line. */
function normalize(text: string): string {
  return text.replace(/\r\n/g, '\n').replace(/\r/g, '\n');
}

export function LiveOutput({ text, waiting = false }: { text: string; waiting?: boolean }): ReactNode {
  const scroller = useRef<HTMLPreElement | null>(null);
  const stick = useRef(true);

  const body = normalize(text);
  const shown = MAX_RENDER > 0 && body.length > MAX_RENDER ? body.slice(body.length - MAX_RENDER) : body;

  const onScroll = () => {
    const el = scroller.current;
    if (el) stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
  };

  useEffect(() => {
    const el = scroller.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  });

  return (
    <div className="overflow-hidden rounded-lg border border-separator/50 bg-[#0f1319]">
      <div className="flex items-center justify-between gap-2 border-b border-white/5 px-2 py-1">
        <span className="flex min-w-0 items-center gap-1.5 font-mono text-[10px] uppercase tracking-wide text-white/40">
          <span className="inline-block h-1.5 w-1.5 shrink-0 animate-pulse rounded-full bg-white/50" />
          <span className="truncate">{t('tool_live_output', 'Live output')}</span>
        </span>
        <span className="shrink-0 font-mono text-[10px] text-white/30">{charLabel(text.length)}</span>
      </div>
      <pre
        ref={scroller}
        onScroll={onScroll}
        className="max-h-60 overflow-auto px-2.5 py-2 font-mono text-[11px] leading-[1.6] break-words whitespace-pre-wrap text-[#d7dde7]"
      >
        {shown || (waiting
          ? <span className="text-white/40">{t('tool_live_output_waiting', 'Waiting for output…')}</span>
          : null)}
        <span className="stream-cursor text-accent">▌</span>
      </pre>
    </div>
  );
}
