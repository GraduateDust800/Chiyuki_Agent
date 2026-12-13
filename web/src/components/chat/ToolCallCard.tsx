import { createElement, useMemo, useState, type ReactNode } from 'react';
import { Chip } from '@heroui/react';
import { t } from '../../lib/i18n';
import type { ToolCall } from '../../types';
import { candidatesFor, parseToolOutput, viewByName } from './tools';
import { errorOf, isRecord, ToolError } from './tools/shared';
import { isQuietPreview, previewFor } from './tools/ArgsPreview';
import { JsonView } from './tools/JsonView';
import { LiveOutput } from './tools/LiveOutput';

const WRENCH_ICON = (
  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
    <path d="M14.7 6.3a1 1 0 000 1.4l1.6 1.6a1 1 0 001.4 0l3.77-3.77a6 6 0 01-7.94 7.94l-6.91 6.91a2.12 2.12 0 01-3-3l6.91-6.91a6 6 0 017.94-7.94l-3.76 3.76z" />
  </svg>
);

export function ToolCallCard({
  tool,
  autoOpen = false,
}: {
  tool: ToolCall;
  /** True only for the newest tool call in the transcript. */
  autoOpen?: boolean;
}): ReactNode {
  const raw = tool.output ?? '';
  const argsRaw = tool.argsRaw ?? '';
  const streaming = tool.status === 'streaming';
  // Arguments are complete but the executor has not reached this call yet
  // (tools of one round run one after another). It is *not* receiving anything
  // anymore, so the card must not say so.
  const queued = tool.status === 'queued';
  const running = tool.status === 'running' || streaming || queued;
  const data = useMemo(() => parseToolOutput(raw), [raw]);
  const candidates = useMemo(() => candidatesFor(tool.name), [tool.name]);
  const props = { tool, data, raw, running };
  const matched = candidates.find((candidate) => {
    try {
      return candidate.matches(props);
    } catch {
      return false;
    }
  }) || null;
  // A call that is still being written has no output to match on, so the
  // header (icon, title) falls back to the tool's own result view by name —
  // the card then looks the same before and after it runs.
  const view = matched ?? (running && !raw ? viewByName(tool.name) ?? null : null);
  // Live arguments preview: shell/code highlight themselves, a few tools get
  // their own visualisation, and the rest just say "receiving".
  const preview = useMemo(() => previewFor(tool.name), [tool.name]);
  const quietPreview = isQuietPreview(preview);
  const previewBody =
    streaming || queued
      ? createElement(preview.render, { raw: argsRaw, tool })
      : running && !raw && !quietPreview
        ? createElement(preview.render, { raw: '', tool })
        : null;
  // A tool that reports progress while it runs (a long shell command) feeds
  // ``liveOutput``; the final result replaces it when the call ends. A tool
  // that only declares ``live_output`` in its schema gets the panel opened as
  // soon as it starts, so the wait is visible even before the first chunk.
  const liveOutput = tool.liveOutput ?? '';
  const liveWaiting = tool.status === 'running' && !liveOutput && liveRequested(tool.args);

  const error = errorOf(data, raw);

  // ``null`` means "follow the automatic preference"; a click pins it.
  const [manualOpen, setManualOpen] = useState<boolean | null>(null);
  // Only the newest tool call unfolds on its own — older results stay folded so
  // a long tool chain cannot bury the answer. The newest error always opens;
  // an older failure stays folded but keeps its red "Failed" chip. A card with
  // no output yet (still running) has nothing worth unfolding.
  // A streaming card also auto-opens so the user sees the "Receiving…" state
  // instead of a frozen cursor in the answer bubble.
  const autoPrefersOpen =
    autoOpen && (streaming || queued ? true : error ? true : view ? !!view.defaultOpen : raw.trim().length > 0);
  const open = manualOpen ?? autoPrefersOpen;
  const [showArgs, setShowArgs] = useState(false);
  const argsJson = tool.args ? JSON.stringify(tool.args, null, 2) : '';
  const title = view ? safeCall(() => view.title(props), tool.name) : tool.name;
  // While the payload is still arriving the preview knows the most about it
  // (the command, the path, the query…), so its summary wins.
  const liveSummary =
    preview.summary && (streaming || queued || (running && !raw && !quietPreview))
      ? safeCall(() => preview.summary!({ raw: argsRaw, tool }), '')
      : '';
  const summary = liveSummary || (view?.summary ? safeCall(() => view.summary!(props), '') : '');

  // When the payload is just ``{success:false, error}`` the banner already says
  // it all — don't repeat the same JSON underneath.
  const extraKeys = isRecord(data)
    ? Object.keys(data).filter((key) => !['success', 'ok', 'error', 'message'].includes(key)).length
    : 0;
  const body: ReactNode = view
    ? createElement(view.render, props)
    : raw && (!error || extraKeys > 0)
      ? <JsonView data={data} raw={raw} />
      : null;

  return (
    <div className="my-2 overflow-hidden rounded-2xl border border-border bg-surface shadow-sm">
      <div className="flex w-full items-center gap-2 px-3 py-2 text-sm">
        <button
          type="button"
          className="flex min-w-0 flex-1 items-center gap-2 text-left transition"
          onClick={() => setManualOpen((value) => !(value ?? open))}
        >
          <span className={streaming || (running && !queued) ? 'animate-pulse text-accent' : 'text-muted'}>{view?.icon ?? WRENCH_ICON}</span>
          <span className="shrink-0 truncate font-medium">{title}</span>
          {summary && (
            <span className="hidden min-w-0 truncate text-[11px] text-muted sm:inline" title={summary}>
              {summary}
            </span>
          )}
        </button>
        <Chip
          size="sm"
          color={streaming ? 'accent' : running ? 'warning' : error ? 'danger' : 'success'}
          variant="soft"
        >
          {streaming
            ? t('tool_streaming', 'Receiving…')
            : queued
              ? t('tool_queued', 'Queued')
              : running
                ? t('tool_running', 'Running...')
                : error
                  ? t('tool_failed', 'Failed')
                  : t('tool_done', 'Done')}
        </Chip>
        <button
          type="button"
          className={`chevron text-muted ${open ? 'open' : ''}`}
          onClick={() => setManualOpen((value) => !(value ?? open))}
          aria-label={open ? t('tool_collapse', 'Collapse') : t('tool_expand', 'Expand')}
        >
          ▶
        </button>
      </div>

      {open && (
        <div className="animate-pop-in flex flex-col gap-2 border-t border-separator px-3 py-2.5">
          {previewBody}

          {running && (liveOutput || liveWaiting) && (
            <LiveOutput text={liveOutput} waiting={liveWaiting} />
          )}

          {running && !previewBody && !liveOutput && !liveWaiting && (
            <div className="text-xs text-muted">
              {queued ? t('tool_queued_wait', 'Waiting for its turn…') : t('tool_waiting', 'Waiting for result...')}
            </div>
          )}

          {error && <ToolError message={error} />}

          {!running && body}

          {!running && !body && !error && !view && (
            <div className="text-xs text-muted">{raw || 'null'}</div>
          )}

          {argsJson && (
            <div>
              <button
                type="button"
                className="inline-flex items-center gap-1 self-start rounded-md px-1 py-0.5 text-[11px] font-medium uppercase tracking-wide text-muted transition hover:bg-surface-hover hover:text-foreground"
                onClick={() => setShowArgs((value) => !value)}
              >
                <span className="font-mono text-[10px]">{showArgs ? '−' : '+'}</span>
                {t('tool_args', 'Arguments')}
              </button>
              {showArgs && (
                <pre className="mt-1 max-h-60 overflow-auto rounded-lg bg-default p-2.5 text-xs">{argsJson}</pre>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function liveRequested(args: unknown): boolean {
  if (!isRecord(args)) return false;
  const value = args.live_output;
  return value === true || value === 1
    || (typeof value === 'string' && ['1', 'true', 'yes', 'on'].includes(value.trim().toLowerCase()));
}

function safeCall(fn: () => string, fallback: string): string {
  try {
    return fn() || fallback;
  } catch {
    return fallback;
  }
}
