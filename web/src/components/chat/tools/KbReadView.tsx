import { useState, type ReactNode } from 'react';
import { t } from '../../../lib/i18n';
import { Markdown } from '../Markdown';
import { isRecord, numOf, Pill, text, type ToolViewProps } from './shared';

/** ``kb_read`` reads a line range out of a knowledge-base file. */
export function KbReadView({ data }: ToolViewProps): ReactNode {
  const [expanded, setExpanded] = useState(false);
  if (!isRecord(data)) return null;
  const content = text(data.content);
  if (!content) return null;
  const name = text(data.name) || text(data.title) || t('tool_kb_file', '知识库文件');
  const start = numOf(data.start_line);
  const end = numOf(data.end_line);
  const total = numOf(data.total_lines);
  const long = content.length > 1200;
  const shown = expanded || !long ? content : `${content.slice(0, 1200)}…`;

  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
        <span className="min-w-0 truncate font-medium text-foreground/85" title={name}>{name}</span>
        {start != null && (
          <Pill>
            L{start}{end != null ? `–${end}` : ''}
            {total != null ? ` / ${total}` : ''}
          </Pill>
        )}
      </div>
      <div className="relative overflow-hidden rounded-lg border border-separator/60 bg-default/40 px-2.5 py-2">
        <div className="markdown-body text-xs">
          <Markdown text={shown} />
        </div>
        {!expanded && long && (
          <div className="pointer-events-none absolute inset-x-0 bottom-0 h-10 bg-gradient-to-t from-default to-transparent" />
        )}
      </div>
      {long && (
        <button
          type="button"
          onClick={() => setExpanded((value) => !value)}
          className="self-start rounded-lg px-1.5 py-0.5 text-[11px] font-medium text-accent transition hover:bg-accent/10"
        >
          {expanded ? t('tool_collapse', '收起') : t('web_expand_full', '展开全文')}
        </button>
      )}
    </div>
  );
}
