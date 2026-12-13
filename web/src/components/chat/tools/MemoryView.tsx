import { useState, type ReactNode } from 'react';
import { t } from '../../../lib/i18n';
import {
  formatBytes,
  isRecord,
  KeyValueGrid,
  MiniBar,
  numOf,
  Pill,
  recordsOf,
  ShowMore,
  text,
  ToolSection,
  type ToolViewProps,
} from './shared';

/** First array-of-records found under any of the candidate keys. */
function pickItems(data: Record<string, unknown>, keys: string[]): Record<string, unknown>[] | null {
  for (const key of keys) {
    const value = data[key];
    if (Array.isArray(value) && value.length) {
      return recordsOf(value);
    }
  }
  return null;
}

function ItemBody({ body }: { body: string }): ReactNode {
  const [open, setOpen] = useState(false);
  if (!body) return null;
  const long = body.length > 260;
  const shown = open || !long ? body : `${body.slice(0, 260)}…`;
  return (
    <div className="mt-1 text-[11px] leading-[1.65] text-foreground/80">
      <span className="whitespace-pre-wrap break-words">{shown}</span>
      {long && (
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className="ml-1 text-accent hover:underline"
        >
          {open ? t('tool_collapse', '收起') : t('tool_expand', '展开')}
        </button>
      )}
    </div>
  );
}

function MemoryItem({ item, index }: { item: Record<string, unknown>; index: number }): ReactNode {
  const title = text(item.title) || text(item.name) || text(item.file);
  const body =
    text(item.content) || text(item.text) || text(item.snippet) || text(item.summary) || text(item.message);
  const type = text(item.atom_type) || text(item.type);
  const status = text(item.status);
  const score = numOf(item.score);
  const importance = numOf(item.importance) ?? numOf(item.effective_importance);
  const tags = Array.isArray(item.tags) ? item.tags.map((tag) => text(tag)).filter(Boolean) : [];
  const topics = Array.isArray(item.topics) ? item.topics.map((topic) => text(topic)).filter(Boolean) : [];
  const startLine = numOf(item.start_line);
  const endLine = numOf(item.end_line);
  const size = numOf(item.size_bytes) ?? numOf(item.size);

  return (
    <div className="rounded-lg border border-separator/60 bg-default/50 px-2.5 py-1.5">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-accent/15 text-[10px] font-semibold tabular-nums text-accent">
          {index + 1}
        </span>
        {title && <span className="min-w-0 truncate text-xs font-medium">{title}</span>}
        {startLine != null && (
          <Pill>
            L{startLine}
            {endLine != null ? `–${endLine}` : ''}
          </Pill>
        )}
        {type && <Pill tone="accent">{type}</Pill>}
        {status && status !== 'active' && <Pill tone="warning">{status}</Pill>}
        {importance != null && (
          <Pill tone={importance >= 8 ? 'danger' : importance >= 5 ? 'accent' : 'muted'}>
            {t('memory_importance', '重要性 {v}').replace('{v}', String(importance))}
          </Pill>
        )}
        {score != null && <Pill tone="success">score {score.toFixed(2)}</Pill>}
        {size != null && <Pill>{formatBytes(size)}</Pill>}
      </div>
      <ItemBody body={body} />
      {(tags.length > 0 || topics.length > 0) && (
        <div className="mt-1 flex flex-wrap gap-1">
          {[...tags, ...topics].slice(0, 10).map((tag, tagIndex) => (
            <span key={`${tag}-${tagIndex}`} className="rounded bg-default px-1.5 py-0.5 text-[10px] text-muted">
              #{tag}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

function StatsView({ data }: { data: Record<string, unknown> }): ReactNode {
  const distribution = isRecord(data.type_distribution) ? data.type_distribution : null;
  const entries = distribution ? Object.entries(distribution).map(([key, value]) => [key, numOf(value) ?? 0] as const) : [];
  const total = entries.reduce((sum, [, value]) => sum + value, 0) || 1;
  return (
    <div className="flex flex-col gap-2">
      <KeyValueGrid
        items={Object.entries(data)
          .filter(([key, value]) => key !== 'type_distribution' && key !== 'success' && (typeof value === 'number' || typeof value === 'string'))
          .slice(0, 10)
          .map(([key, value]) => [key, String(value)])}
      />
      {entries.length > 0 && (
        <ToolSection title={t('memory_types', '类型分布')}>
          <div className="flex flex-col gap-1.5">
            {entries.map(([key, value]) => (
              <div key={key}>
                <div className="mb-0.5 flex items-center justify-between text-[11px]">
                  <span className="truncate text-muted">{key}</span>
                  <span className="tabular-nums text-foreground/70">{value}</span>
                </div>
                <MiniBar percent={(value / total) * 100} />
              </div>
            ))}
          </div>
        </ToolSection>
      )}
    </div>
  );
}

export function MemoryView({ data, tool }: ToolViewProps): ReactNode {
  const [limit, setLimit] = useState(18);
  if (!isRecord(data)) return null;

  if (tool.name === 'get_memory_stats') return <StatsView data={data} />;

  const items = pickItems(data, ['memories', 'results', 'files', 'items', 'atoms', 'entries']);
  if (items && items.length) {
    return (
      <div className="flex flex-col gap-1.5">
        <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
          <span>
            {t('memory_count', '{n} 条').replace('{n}', String(numOf(data.count) ?? numOf(data.total) ?? items.length))}
          </span>
          {text(data.query) && <Pill tone="accent">{text(data.query)}</Pill>}
          {numOf(data.offset) != null && numOf(data.offset)! > 0 && (
            <Pill>offset {numOf(data.offset)}</Pill>
          )}
        </div>
        <div className="flex flex-col gap-1">
          {items.slice(0, limit).map((item, index) => (
            <MemoryItem key={index} item={item} index={index} />
          ))}
        </div>
        <ShowMore total={items.length} shown={Math.min(limit, items.length)} onMore={() => setLimit((v) => v + 30)} />
      </div>
    );
  }

  // Single-record results: storage confirmations, removals, imports, etc.
  if (text(data.message) || text(data.content)) {
    return (
      <div className="flex flex-col gap-1.5">
        {text(data.message) && <div className="text-xs text-foreground/80">{text(data.message)}</div>}
        {text(data.content) && (
          <div className="rounded-lg border border-separator/60 bg-default/50 px-2.5 py-1.5 text-[11px] leading-[1.6]">
            {text(data.content)}
          </div>
        )}
        <KeyValueGrid
          items={[
            ['id', text(data.atom_id) || text(data.id)],
            ['name', text(data.name)],
            ['file', text(data.path)],
            ['size', text(data.size)],
          ]}
        />
      </div>
    );
  }

  return null;
}
