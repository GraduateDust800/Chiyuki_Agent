import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import hljs from 'highlight.js';

const MAX_GUTTER_LINES = 5000;

export function CodeEditor({
  value,
  format,
  onChange,
}: {
  value: string;
  format: string;
  onChange: (value: string) => void;
}): ReactNode {
  const taRef = useRef<HTMLTextAreaElement>(null);
  const preRef = useRef<HTMLPreElement>(null);
  const codeRef = useRef<HTMLElement>(null);
  const gutterRef = useRef<HTMLDivElement>(null);
  const [activeLine, setActiveLine] = useState(0);

  const sync = useCallback(() => {
    const ta = taRef.current;
    if (!ta) return;
    if (preRef.current) {
      preRef.current.scrollTop = ta.scrollTop;
      preRef.current.scrollLeft = ta.scrollLeft;
    }
    if (gutterRef.current) {
      gutterRef.current.style.transform = `translateY(${-ta.scrollTop}px)`;
    }
  }, []);

  useEffect(() => {
    const code = codeRef.current;
    if (!code) return;
    const text = value + (value.endsWith('\n') ? ' ' : '');
    code.textContent = text;
    code.className = 'hljs language-' + (format || 'plaintext');
    try {
      hljs.highlightElement(code);
    } catch {
      /* keep plain */
    }
    const raf = requestAnimationFrame(sync);
    return () => cancelAnimationFrame(raf);
  }, [value, format, sync]);

  const syncActiveLine = useCallback(() => {
    const ta = taRef.current;
    if (!ta) return;
    const idx = ta.value.slice(0, ta.selectionStart ?? 0).split('\n').length - 1;
    setActiveLine((prev) => (prev === idx ? prev : idx));
  }, []);

  const lineCount = Math.min(value.length ? value.split('\n').length : 1, MAX_GUTTER_LINES);

  return (
    <div className="code-editor">
      <div ref={gutterRef} className="code-gutter" aria-hidden="true">
        {Array.from({ length: lineCount }, (_, i) => (
          <span key={i} className={i === activeLine ? 'is-current' : undefined}>
            {i + 1}
          </span>
        ))}
      </div>
      <pre ref={preRef} className="code-highlight" aria-hidden="true">
        <code ref={codeRef} className="hljs" />
      </pre>
      <textarea
        ref={taRef}
        value={value}
        spellCheck={false}
        wrap="off"
        placeholder=""
        aria-label="Configuration source"
        onChange={(e) => {
          onChange(e.target.value);
          syncActiveLine();
        }}
        onScroll={sync}
        onSelect={syncActiveLine}
        onClick={syncActiveLine}
        onKeyUp={syncActiveLine}
      />
    </div>
  );
}
