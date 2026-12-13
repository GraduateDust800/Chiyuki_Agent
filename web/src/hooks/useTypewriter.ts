import { useEffect, useRef, useState } from 'react';

/** Re-render cadence for short replies (~60fps). */
const RENDER_MIN_INTERVAL = 16;
/**
 * Long replies re-parse (marked + DOMPurify + hljs) more slowly so a multi-KB
 * summary does not jank the tab while it is still typing out.
 */
const LONG_TEXT_LENGTH = 2000;
const LONG_TEXT_INTERVAL = 32;
/** Natural typing speed once the backlog has been drained. */
const MIN_CHARS_PER_SEC = 70;
/** Upper bound: a huge backlog still *types*, it never pops in whole. */
const MAX_CHARS_PER_SEC = 1200;
/** Roughly how long a burst of backlog should take to catch up. */
const CATCHUP_WINDOW_MS = 1200;
/** Clamp a frame delta so returning from a background tab does not jump. */
const MAX_ELAPSED_MS = 120;

export interface TypewriterState {
  /** Text revealed so far. */
  displayed: string;
  /** True while characters are still being revealed. */
  typing: boolean;
}

/**
 * Reveals `text` progressively. The reveal never falls back to "show the rest
 * at once": the speed adapts to the backlog (faster when the model outruns the
 * animation, slower — natural — when it has caught up), so a long final summary
 * keeps typing character by character instead of snapping into place.
 */
export function useTypewriter(text: string, streaming: boolean): TypewriterState {
  const [displayed, setDisplayed] = useState(() => (streaming ? '' : text));
  const [typing, setTyping] = useState(false);
  const textRef = useRef(text);
  const lenRef = useRef(streaming ? 0 : text.length);
  const rafRef = useRef<number | null>(null);
  const lastRef = useRef(0);

  const stop = () => {
    if (rafRef.current !== null) {
      cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
  };

  const tick = (ts: number) => {
    rafRef.current = null;
    const full = textRef.current;
    const elapsed = Math.min(Math.max(0, ts - lastRef.current), MAX_ELAPSED_MS);
    const interval = full.length >= LONG_TEXT_LENGTH ? LONG_TEXT_INTERVAL : RENDER_MIN_INTERVAL;
    if (elapsed >= interval) {
      const remaining = full.length - lenRef.current;
      if (remaining > 0) {
        // Chase the backlog: enough characters per second to finish it within
        // ~CATCHUP_WINDOW_MS, clamped between a natural pace and a hard cap.
        const byWindow = (remaining * 1000) / CATCHUP_WINDOW_MS;
        const rate = Math.min(MAX_CHARS_PER_SEC, Math.max(MIN_CHARS_PER_SEC, byWindow));
        let step = Math.round((rate * elapsed) / 1000);
        if (remaining <= 3) step = 1;
        step = Math.max(1, Math.min(remaining, step));
        lenRef.current += step;
        setDisplayed(full.substring(0, lenRef.current));
        lastRef.current = ts;
      }
    }
    if (lenRef.current >= textRef.current.length) {
      setTyping(false);
      return;
    }
    rafRef.current = requestAnimationFrame(tick);
  };

  const start = () => {
    if (rafRef.current !== null) return;
    lastRef.current = performance.now();
    setTyping(true);
    rafRef.current = requestAnimationFrame(tick);
  };

  useEffect(() => {
    textRef.current = text;
    if (text.length < lenRef.current) {
      // Text was replaced by a shorter version (regenerate / version switch):
      // land it immediately rather than leaving stale characters behind.
      stop();
      lenRef.current = text.length;
      setDisplayed(text);
      setTyping(false);
      return;
    }
    if (lenRef.current < text.length) start();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [text]);

  useEffect(() => {
    // The turn may complete while the tail is still being typed out.
    if (lenRef.current < textRef.current.length) start();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [streaming]);

  useEffect(() => stop, []);

  return { displayed, typing };
}
