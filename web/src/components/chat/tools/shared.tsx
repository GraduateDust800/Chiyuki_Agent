import { useMemo, useState, type ComponentType, type ReactNode } from 'react';
import hljs from 'highlight.js';
import { t } from '../../../lib/i18n';
import { getStreamingLimit } from '../../../lib/config';
import type { ToolCall } from '../../../types';

/** Props every tool renderer receives. */
export interface ToolViewProps {
  tool: ToolCall;
  /** Parsed JSON payload when the raw output was valid JSON, otherwise the raw string. */
  data: unknown;
  /** Raw output string exactly as the tool returned it. */
  raw: string;
  running: boolean;
}

/** A renderer for one or more tool names. Return ``null`` to fall through. */
export interface ToolView {
  id: string;
  /** Tool names this renderer claims (exact match). */
  names: string[];
  icon: ReactNode;
  title: (p: ToolViewProps) => string;
  /** Short summary shown in the collapsed header. */
  summary?: (p: ToolViewProps) => string;
  /** Cheap pure check so the card knows whether to mount this renderer. */
  matches: (p: ToolViewProps) => boolean;
  defaultOpen?: boolean;
  render: ComponentType<ToolViewProps>;
}

/* ------------------------------------------------------------------ utils */

export function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

export function text(value: unknown): string {
  if (value == null) return '';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  return '';
}

export function numOf(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (typeof value === 'string' && value.trim() !== '') {
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

export function listOf(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

export function recordsOf(value: unknown): Record<string, unknown>[] {
  return listOf(value).filter(isRecord);
}

/** Read a dotted path such as ``a.b.0.c`` out of an unknown payload. */
export function get(value: unknown, path: string): unknown {
  let cur: unknown = value;
  for (const part of path.split('.')) {
    if (Array.isArray(cur)) {
      const idx = Number(part);
      cur = Number.isInteger(idx) ? cur[idx] : undefined;
    } else if (isRecord(cur)) {
      cur = cur[part];
    } else {
      return undefined;
    }
    if (cur == null) return undefined;
  }
  return cur;
}

/** Pull the error message out of a tool payload, if any. */
export function errorOf(data: unknown, raw: string): string | null {
  if (isRecord(data)) {
    if (data.success === false || data.ok === false) {
      return text(data.error) || text(data.message) || t('tool_failed', 'Failed');
    }
    const err = data.error;
    if (typeof err === 'string' && err.trim()) return err.trim();
  }
  return null;
}

/* ------------------------------------------------- HTML artifact helpers */

const HTML_EXT = /\.html?$/i;

/** True when ``line`` is a lone absolute (or ``~/``) path to an HTML file. */
export function isArtifactPath(line: string): boolean {
  const value = String(line || '').trim();
  if (!value || /\s/.test(value)) return false;
  if (!HTML_EXT.test(value)) return false;
  return value.startsWith('/') || value.startsWith('~/');
}

/**
 * Path of an HTML artifact produced by this tool call, if any.
 *
 * Two sources are recognised:
 *   * ``write_file`` / ``edit_file`` / ``read_file`` results carrying an
 *     ``.html`` / ``.htm`` path in ``data.path``;
 *   * a shell result whose stdout ends with a bare artifact path — this is how
 *     ``html-artifacts``' ``open-artifact.sh`` reports where it saved the file.
 *
 * The shell branch deliberately requires an ``artifacts`` directory component,
 * so an ordinary ``ls`` of a website folder does not hijack the terminal card.
 */
export function artifactPathOf(tool: ToolCall, data: unknown): string {
  if (isRecord(data)) {
    const direct = text(data.path) || text(data.artifact_path);
    if (direct && HTML_EXT.test(direct)) return direct;
  }
  if (!isRecord(data)) return '';
  const stdout = text(data.stdout) || text(data.output);
  if (!stdout) return '';
  const lines = stdout.split('\n').map((line) => line.trim()).filter(Boolean);
  for (let i = lines.length - 1; i >= 0; i -= 1) {
    const line = lines[i];
    if (!isArtifactPath(line)) continue;
    if (!/\/artifacts?\//i.test(line)) continue;
    return line;
  }
  return '';
}

export function formatDuration(seconds: number | null): string {
  if (seconds == null || !Number.isFinite(seconds)) return '—';
  const total = Math.max(0, Math.round(seconds));
  if (total < 60) return `${total}s`;
  const h = Math.floor(total / 3600);
  const m = Math.round((total % 3600) / 60);
  if (h > 0) return `${h}h ${m}m`;
  return `${m}m`;
}

export function formatDistance(meters: number | null): string {
  if (meters == null || !Number.isFinite(meters)) return '—';
  if (meters < 1000) return `${Math.round(meters)} m`;
  return `${(meters / 1000).toFixed(meters < 10000 ? 1 : 0)} km`;
}

export function formatBytes(bytes: number | null): string {
  if (bytes == null || !Number.isFinite(bytes)) return '—';
  const units = ['B', 'KB', 'MB', 'GB'];
  let value = bytes;
  let i = 0;
  while (value >= 1024 && i < units.length - 1) {
    value /= 1024;
    i += 1;
  }
  return `${i === 0 ? Math.round(value) : value.toFixed(1)} ${units[i]}`;
}

/* ------------------------------------------------------ shared components */

export function ToolError({ message }: { message: string }): ReactNode {
  return (
    <div className="flex items-start gap-2 rounded-xl border border-danger/30 bg-danger/10 px-2.5 py-2 text-xs text-danger">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="mt-0.5 shrink-0">
        <circle cx="12" cy="12" r="10" />
        <line x1="12" y1="8" x2="12" y2="12" />
        <line x1="12" y1="16" x2="12.01" y2="16" />
      </svg>
      <span className="min-w-0 break-words whitespace-pre-wrap">{message}</span>
    </div>
  );
}

export function ToolSection({
  title,
  right,
  children,
  className = '',
}: {
  title?: ReactNode;
  right?: ReactNode;
  children: ReactNode;
  className?: string;
}): ReactNode {
  return (
    <div className={`rounded-xl border border-separator/60 bg-default/50 p-2.5 ${className}`}>
      {(title || right) && (
        <div className="mb-1.5 flex items-center justify-between gap-2 text-[11px] font-medium uppercase tracking-wide text-muted">
          <span className="truncate">{title}</span>
          {right}
        </div>
      )}
      {children}
    </div>
  );
}

export function KeyValueGrid({ items }: { items: Array<[string, ReactNode]> }): ReactNode {
  const visible = items.filter(([, value]) => value !== '' && value != null);
  if (!visible.length) return null;
  return (
    <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs">
      {visible.map(([key, value], index) => (
        <div key={`${key}-${index}`} className="contents">
          <dt className="whitespace-nowrap text-muted">{key}</dt>
          <dd className="min-w-0 break-words">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Pill({
  children,
  tone = 'muted',
}: {
  children: ReactNode;
  tone?: 'muted' | 'accent' | 'success' | 'danger' | 'warning';
}): ReactNode {
  const tones: Record<string, string> = {
    muted: 'bg-default text-muted',
    accent: 'bg-accent/15 text-accent',
    success: 'bg-success/15 text-success',
    danger: 'bg-danger/15 text-danger',
    warning: 'bg-warning/15 text-warning',
  };
  return (
    <span className={`shrink-0 rounded-md px-1.5 py-0.5 text-[10px] font-medium leading-none ${tones[tone]}`}>
      {children}
    </span>
  );
}

export function ShowMore({
  total,
  shown,
  onMore,
}: {
  total: number;
  shown: number;
  onMore: () => void;
}): ReactNode {
  if (shown >= total) return null;
  return (
    <button
      type="button"
      onClick={onMore}
      className="mt-1 w-full rounded-lg px-2 py-1 text-[11px] font-medium text-accent transition hover:bg-accent/10"
    >
      {t('tool_show_more', 'Show {n} more').replace('{n}', String(total - shown))}
    </button>
  );
}

function escapeHtml(input: string): string {
  return input
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

/** Map a file extension to a highlight.js language id. */
export function langFromPath(path: string): string {
  const ext = (path.split('.').pop() || '').toLowerCase();
  const map: Record<string, string> = {
    ts: 'typescript',
    tsx: 'typescript',
    js: 'javascript',
    jsx: 'javascript',
    mjs: 'javascript',
    cjs: 'javascript',
    py: 'python',
    json: 'json',
    md: 'markdown',
    css: 'css',
    scss: 'scss',
    html: 'xml',
    xml: 'xml',
    yml: 'yaml',
    yaml: 'yaml',
    sh: 'bash',
    bash: 'bash',
    zsh: 'bash',
    rs: 'rust',
    go: 'go',
    c: 'c',
    h: 'c',
    cpp: 'cpp',
    hpp: 'cpp',
    java: 'java',
    kt: 'kotlin',
    rb: 'ruby',
    php: 'php',
    sql: 'sql',
    toml: 'ini',
    ini: 'ini',
    lua: 'lua',
    swift: 'swift',
  };
  return map[ext] || '';
}

const COPY_ICON = (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
    <rect x="9" y="9" width="13" height="13" rx="2" ry="2" />
    <path d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1" />
  </svg>
);
const CHECK_ICON = (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
    <polyline points="20 6 9 17 4 12" />
  </svg>
);

export function CopyButton({ value }: { value: string }): ReactNode {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="shrink-0 rounded-md p-1 text-muted transition hover:bg-surface-hover hover:text-foreground"
      title={t('copy_code', 'Copy')}
      onClick={async (event) => {
        event.stopPropagation();
        try {
          await navigator.clipboard.writeText(value);
        } catch {
          const ta = document.createElement('textarea');
          ta.value = value;
          ta.style.position = 'fixed';
          ta.style.opacity = '0';
          document.body.appendChild(ta);
          ta.select();
          document.execCommand('copy');
          document.body.removeChild(ta);
        }
        setCopied(true);
        setTimeout(() => setCopied(false), 1600);
      }}
    >
      {copied ? <span className="text-success">{CHECK_ICON}</span> : COPY_ICON}
    </button>
  );
}

/**
 * Highlighted code block with optional line numbers. Line numbers are only
 * useful for file reads, so they stay opt-in.
 */
export function CodeBlock({
  code,
  language,
  maxHeight = 320,
  lineNumbers = false,
  startLine = 1,
  toolbar,
}: {
  code: string;
  language?: string;
  maxHeight?: number;
  lineNumbers?: boolean;
  startLine?: number;
  toolbar?: ReactNode;
}): ReactNode {
  const html = useMemo(() => {
    const source = code ?? '';
    if (!source) return '';
    // Keep the payload snappy: huge blobs skip highlighting entirely.
    // Configurable via ``streaming_limits.code_highlight`` (0 = unlimited).
    const limit = getStreamingLimit('code_highlight', 80_000);
    if (limit > 0 && source.length > limit) return escapeHtml(source);
    const lang = language || '';
    try {
      if (lang && hljs.getLanguage(lang)) {
        return hljs.highlight(source, { language: lang, ignoreIllegals: true }).value;
      }
      return hljs.highlightAuto(source).value;
    } catch {
      return escapeHtml(source);
    }
  }, [code, language]);

  const lineCount = useMemo(() => (code ? code.split('\n').length : 0), [code]);

  return (
    <div className="overflow-hidden rounded-lg border border-separator/50 bg-[#0f1319] text-[12px] text-[#d7dde7]">
      <div className="flex items-center justify-between gap-2 border-b border-white/5 px-2 py-1">
        <span className="truncate font-mono text-[10px] uppercase tracking-wide text-white/40">
          {language || 'text'}
        </span>
        <div className="flex items-center gap-1">
          {toolbar}
          <CopyButton value={code} />
        </div>
      </div>
      <div className="overflow-auto" style={{ maxHeight }}>
        <div className="flex min-w-full font-mono leading-[1.55]">
          {lineNumbers && (
            <div className="sticky left-0 shrink-0 select-none border-r border-white/5 bg-[#0b0f14] px-2 py-2 text-right text-[11px] text-white/25">
              {Array.from({ length: lineCount }, (_, i) => (
                <div key={i}>{startLine + i}</div>
              ))}
            </div>
          )}
          <pre className="min-w-0 flex-1 px-2.5 py-2">
            <code className="hljs !bg-transparent !p-0" dangerouslySetInnerHTML={{ __html: html || ' ' }} />
          </pre>
        </div>
      </div>
    </div>
  );
}

/** Tiny inline bar used by list-ish renderers for proportions. */
export function MiniBar({ percent, tone = 'accent' }: { percent: number; tone?: string }): ReactNode {
  const tones: Record<string, string> = {
    accent: 'bg-accent',
    success: 'bg-success',
    warning: 'bg-warning',
    danger: 'bg-danger',
  };
  return (
    <div className="h-1.5 w-full overflow-hidden rounded-full bg-default">
      <div
        className={`h-full rounded-full transition-all ${tones[tone] || tones.accent}`}
        style={{ width: `${Math.max(0, Math.min(100, Math.round(percent)))}%` }}
      />
    </div>
  );
}
