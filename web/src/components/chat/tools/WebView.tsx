import { useState, type ReactNode } from 'react';
import { t } from '../../../lib/i18n';
import { Markdown } from '../Markdown';
import { isRecord, Pill, recordsOf, text, type ToolViewProps } from './shared';

function hostOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, '');
  } catch {
    return '';
  }
}

function ExternalLink({ href, children }: { href: string; children: ReactNode }): ReactNode {
  if (!href) return <>{children}</>;
  return (
    <a href={href} target="_blank" rel="noreferrer" className="hover:text-accent hover:underline">
      {children}
    </a>
  );
}

export function SearchResultsView({ data, tool }: ToolViewProps): ReactNode {
  const [limit, setLimit] = useState(6);
  if (!isRecord(data)) return null;
  const results = recordsOf(data.results);
  if (!results.length) return null;
  const shown = results.slice(0, limit);
  const args = isRecord(tool.args) ? tool.args : {};
  const query = text(data.query) || text(args.query);

  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
        {query && <span className="truncate rounded bg-default px-1.5 py-0.5">{query}</span>}
        {text(data.source) && <Pill tone="accent">{text(data.source)}</Pill>}
        <span className="ml-auto tabular-nums">{results.length}</span>
      </div>
      <div className="flex flex-col gap-1">
        {shown.map((item, index) => {
          const url = text(item.url) || text(item.link) || text(item.href);
          const title = text(item.title) || url;
          return (
            <div key={index} className="rounded-lg border border-separator/60 bg-default/50 px-2.5 py-1.5">
              <div className="flex items-start gap-2">
                <span className="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-accent/15 text-[10px] font-semibold tabular-nums text-accent">
                  {index + 1}
                </span>
                <div className="min-w-0 flex-1">
                  <div className="text-xs font-medium leading-5">
                    <ExternalLink href={url}>{title}</ExternalLink>
                  </div>
                  {hostOf(url) && (
                    <div className="mt-0.5 flex items-center gap-1.5 text-[10px] text-muted">
                      <span className="truncate">{hostOf(url)}</span>
                    </div>
                  )}
                  {text(item.snippet) && (
                    <div className="mt-0.5 line-clamp-3 text-[11px] leading-[1.6] text-muted">
                      {text(item.snippet)}
                    </div>
                  )}
                </div>
              </div>
            </div>
          );
        })}
      </div>
      {results.length > shown.length && (
        <button
          type="button"
          onClick={() => setLimit((v) => v + 10)}
          className="w-full rounded-lg px-2 py-1 text-[11px] font-medium text-accent transition hover:bg-accent/10"
        >
          {t('tool_show_more', 'Show {n} more').replace('{n}', String(results.length - shown.length))}
        </button>
      )}
    </div>
  );
}

export function WebPageView({ data, raw, tool }: ToolViewProps): ReactNode {
  const [expanded, setExpanded] = useState(false);

  if (isRecord(data) && (text(data.content) || text(data.title) || text(data.url))) {
    const url = text(data.url);
    const title = text(data.title) || hostOf(url) || url;
    const content = text(data.content);
    return (
      <div className="flex flex-col gap-1.5">
        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
          <span className="min-w-0 truncate font-medium text-foreground/85">
            <ExternalLink href={url}>{title}</ExternalLink>
          </span>
          {hostOf(url) && <Pill>{hostOf(url)}</Pill>}
          {content && (
            <span className="ml-auto tabular-nums text-muted">
              {content.length} {t('web_chars', '字符')}
            </span>
          )}
        </div>
        {content && (
          <div className={`relative overflow-hidden rounded-lg border border-separator/60 bg-default/40 px-2.5 py-2 ${expanded ? '' : 'max-h-56'}`}>
            <div className="markdown-body text-xs">
              <Markdown text={expanded ? content : `${content.slice(0, 900)}${content.length > 900 ? '…' : ''}`} />
            </div>
            {!expanded && content.length > 900 && (
              <div className="pointer-events-none absolute inset-x-0 bottom-0 h-12 bg-gradient-to-t from-default to-transparent" />
            )}
          </div>
        )}
        {content.length > 900 && (
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            className="self-start rounded-lg px-1.5 py-0.5 text-[11px] font-medium text-accent transition hover:bg-accent/10"
          >
            {expanded ? t('tool_collapse', '收起') : t('web_expand_full', '展开全文')}
          </button>
        )}
      </div>
    );
  }

  // Exa-style tools return plain markdown rather than a JSON envelope.
  if (raw.trim()) {
    const body = expanded ? raw : `${raw.slice(0, 1200)}${raw.length > 1200 ? '…' : ''}`;
    return (
      <div className="flex flex-col gap-1">
        <div className="relative overflow-hidden rounded-lg border border-separator/60 bg-default/40 px-2.5 py-2">
          <div className="markdown-body text-xs">
            <Markdown text={body} />
          </div>
        </div>
        {raw.length > 1200 && (
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            className="self-start rounded-lg px-1.5 py-0.5 text-[11px] font-medium text-accent transition hover:bg-accent/10"
          >
            {expanded ? t('tool_collapse', '收起') : t('web_expand_full', '展开全文')}
          </button>
        )}
      </div>
    );
  }
  return null;
}
