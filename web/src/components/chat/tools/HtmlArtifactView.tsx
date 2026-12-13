import { useEffect, useMemo, useState, type ReactNode } from 'react';
import { t } from '../../../lib/i18n';
import {
  artifactPathOf,
  CodeBlock,
  formatBytes,
  numOf,
  Pill,
  text,
  ToolError,
  type ToolViewProps,
} from './shared';

/**
 * Inline preview for the HTML files produced by skills such as
 * ``html-artifacts``.
 *
 * The file lives on the *server's* disk, so the browser cannot open it
 * directly: it is fetched through ``/api/artifacts/html`` and rendered with
 * ``srcDoc`` inside a sandboxed iframe. The sandbox deliberately omits
 * ``allow-same-origin``, which gives the artifact an opaque origin — its
 * scripts run (charts, slide navigation, toggles all work) but cannot read the
 * WebUI's cookies, storage or DOM.
 */

const SANDBOX =
  'allow-scripts allow-forms allow-popups allow-modals allow-downloads';

const HEIGHTS: Array<{ id: string; px: number; label: string }> = [
  { id: 's', px: 360, label: 'S' },
  { id: 'm', px: 540, label: 'M' },
  { id: 'l', px: 760, label: 'L' },
];

interface ArtifactPayload {
  path: string;
  name: string;
  size: number;
  content: string;
}

function baseName(path: string): string {
  const parts = path.split(/[\\/]/);
  return parts[parts.length - 1] || path;
}

async function readArtifact(path: string): Promise<ArtifactPayload> {
  const response = await fetch(`/api/artifacts/html?path=${encodeURIComponent(path)}`, {
    credentials: 'same-origin',
  });
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  const record = body && typeof body === 'object' && !Array.isArray(body)
    ? (body as Record<string, unknown>)
    : null;
  if (!response.ok || !record || record.success === false) {
    if (response.status === 404) {
      // Older builds of the server have no artifact endpoint yet.
      throw new Error(
        t('artifact_needs_restart', '这个版本的 WebUI 还没有 HTML 预览接口，重启程序后即可使用'),
      );
    }
    const message =
      (record && text(record.error)) ||
      t('artifact_read_failed', '读取失败（{status}）').replace('{status}', String(response.status));
    throw new Error(message);
  }
  return {
    path: text(record.path) || path,
    name: text(record.name) || baseName(path),
    size: numOf(record.size) ?? 0,
    content: text(record.content),
  };
}

function openInNewTab(content: string): void {
  const url = URL.createObjectURL(new Blob([content], { type: 'text/html;charset=utf-8' }));
  window.open(url, '_blank', 'noopener,noreferrer');
  // Give the new tab time to load before the blob disappears.
  window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

function download(content: string, name: string): void {
  const url = URL.createObjectURL(new Blob([content], { type: 'text/html;charset=utf-8' }));
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = name || 'artifact.html';
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

function ToolbarButton({
  children,
  onClick,
  active = false,
  title,
}: {
  children: ReactNode;
  onClick: () => void;
  active?: boolean;
  title?: string;
}): ReactNode {
  return (
    <button
      type="button"
      title={title}
      onClick={(event) => {
        event.stopPropagation();
        onClick();
      }}
      className={`rounded-md border px-2 py-0.5 text-[11px] font-medium transition ${
        active
          ? 'border-accent/40 bg-accent/15 text-accent'
          : 'border-separator/60 bg-default/60 text-muted hover:border-accent/30 hover:text-foreground'
      }`}
    >
      {children}
    </button>
  );
}

export function HtmlArtifactView({ tool, data }: ToolViewProps): ReactNode {
  const path = useMemo(() => artifactPathOf(tool, data), [tool, data]);
  const [reload, setReload] = useState(0);
  const [status, setStatus] = useState<'loading' | 'ready' | 'error'>('loading');
  const [error, setError] = useState('');
  const [payload, setPayload] = useState<ArtifactPayload | null>(null);
  const [mode, setMode] = useState<'preview' | 'source'>('preview');
  const [height, setHeight] = useState<number>(HEIGHTS[1].px);
  const [full, setFull] = useState(false);

  useEffect(() => {
    if (!path) {
      setStatus('error');
      setError(t('artifact_no_path', '这个工具没有产出可预览的 HTML 文件'));
      return;
    }
    let cancelled = false;
    setStatus('loading');
    setError('');
    readArtifact(path)
      .then((result) => {
        if (cancelled) return;
        setPayload(result);
        setStatus('ready');
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setError(err instanceof Error ? err.message : String(err));
        setStatus('error');
      });
    return () => {
      cancelled = true;
    };
  }, [path, reload]);

  const content = payload?.content || '';
  const name = payload?.name || (path ? baseName(path) : 'artifact.html');
  const frameHeight = full ? Math.round(window.innerHeight * 0.8) : height;

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
        <span className="min-w-0 max-w-full truncate font-mono text-foreground/80" title={payload?.path || path}>
          {name}
        </span>
        {status === 'ready' && payload?.size ? <span className="tabular-nums">{formatBytes(payload.size)}</span> : null}
        {path && !path.startsWith('/') ? <Pill>{path}</Pill> : null}
        <div className="ml-auto flex flex-wrap items-center gap-1">
          <ToolbarButton active={mode === 'preview'} onClick={() => setMode('preview')}>
            {t('artifact_preview', '预览')}
          </ToolbarButton>
          <ToolbarButton active={mode === 'source'} onClick={() => setMode('source')}>
            {t('artifact_source', '源码')}
          </ToolbarButton>
          <ToolbarButton onClick={() => setReload((value) => value + 1)} title={t('artifact_refresh', '重新读取')}>
            ↻
          </ToolbarButton>
          {status === 'ready' && (
            <>
              <ToolbarButton onClick={() => openInNewTab(content)} title={t('artifact_open_tab', '在新标签页打开')}>
                {t('artifact_open_tab_short', '新窗口')}
              </ToolbarButton>
              <ToolbarButton onClick={() => download(content, name)} title={t('artifact_download', '下载')}>
                ↓
              </ToolbarButton>
            </>
          )}
        </div>
      </div>

      {status === 'loading' && (
        <div className="flex items-center gap-2 rounded-lg border border-separator/60 bg-default/50 px-2.5 py-3 text-xs text-muted">
          <span className="h-2 w-2 animate-pulse rounded-full bg-accent" />
          {t('artifact_loading', '正在读取 HTML 产物…')}
        </div>
      )}

      {status === 'error' && <ToolError message={error} />}

      {status === 'ready' && mode === 'preview' && (
        <div className="flex flex-col gap-1">
          <div className="flex items-center gap-1 text-[10px] text-muted">
            {HEIGHTS.map((option) => (
              <ToolbarButton
                key={option.id}
                active={!full && height === option.px}
                onClick={() => {
                  setFull(false);
                  setHeight(option.px);
                }}
                title={t('artifact_height', '预览高度 {px}px').replace('{px}', String(option.px))}
              >
                {option.label}
              </ToolbarButton>
            ))}
            <ToolbarButton active={full} onClick={() => setFull((value) => !value)}>
              {t('artifact_full', '大图')}
            </ToolbarButton>
          </div>
          <iframe
            key={`${reload}-${full}-${frameHeight}-${content.length}`}
            title={name}
            sandbox={SANDBOX}
            referrerPolicy="no-referrer"
            srcDoc={content}
            className="w-full rounded-lg border border-separator/60 bg-white"
            style={{ height: frameHeight }}
          />
          <span className="text-[10px] text-muted/70">
            {t(
              'artifact_sandbox_hint',
              '在沙箱内渲染：脚本可运行，但无法访问 WebUI 的登录态与本地存储',
            )}
          </span>
        </div>
      )}

      {status === 'ready' && mode === 'source' && (
        <CodeBlock code={content} language="xml" maxHeight={480} />
      )}
    </div>
  );
}
