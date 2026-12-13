import { useMemo, useState, type ReactNode } from 'react';
import { t } from '../../../lib/i18n';
import {
  CodeBlock,
  formatBytes,
  isRecord,
  KeyValueGrid,
  langFromPath,
  numOf,
  Pill,
  recordsOf,
  ShowMore,
  text,
  ToolSection,
  type ToolViewProps,
} from './shared';

const FILE_ICON = (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
    <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
    <polyline points="14 2 14 8 20 8" />
  </svg>
);
const DIR_ICON = (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
    <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z" />
  </svg>
);

function baseName(path: string): string {
  const parts = path.split(/[\\/]/);
  return parts[parts.length - 1] || path;
}

/** ``12: code`` → ``{ no: 12, code }``; leaves unprefixed lines untouched. */
function stripLinePrefix(line: string, fallback: number): { no: number; code: string } {
  const match = line.match(/^(\d+):\s?(.*)$/);
  if (match) return { no: Number(match[1]), code: match[2] };
  return { no: fallback, code: line };
}

function ReadFileView({ data }: { data: Record<string, unknown> }): ReactNode {
  const path = text(data.path);
  const rawContent = text(data.content);
  const range = text(data.lines_returned);
  const startLine = useMemo(() => {
    const match = range.match(/^(\d+)/);
    return match ? Number(match[1]) : 1;
  }, [range]);

  const code = useMemo(() => rawContent.split('\n').map((line) => stripLinePrefix(line, 0).code).join('\n'), [rawContent]);

  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
        <span className="min-w-0 truncate font-mono text-foreground/80" title={path}>
          {baseName(path) || t('file_unknown', '文件')}
        </span>
        {range && <Pill>{range}</Pill>}
        {numOf(data.total_lines) != null && (
          <span>
            / {numOf(data.total_lines)} {t('file_lines', '行')}
          </span>
        )}
        {text(data.encoding) && <Pill>{text(data.encoding)}</Pill>}
      </div>
      <CodeBlock
        code={code}
        language={langFromPath(path)}
        lineNumbers
        startLine={startLine}
        maxHeight={360}
      />
    </div>
  );
}

function EditFileView({ data, tool }: { data: Record<string, unknown>; tool: ToolViewProps['tool'] }): ReactNode {
  const path = text(data.path);
  const args = isRecord(tool.args) ? tool.args : {};
  const oldText = text(args.old_string);
  const newText = text(args.new_string);
  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
        <span className="truncate font-mono text-foreground/80" title={path}>
          {path || t('file_unknown', '文件')}
        </span>
        <Pill tone="success">{t('file_replaced', '已替换')}</Pill>
      </div>
      {(oldText || newText) && (
        <div className="overflow-hidden rounded-lg border border-separator/60 font-mono text-[11px] leading-[1.55]">
          {oldText && (
            <pre className="max-h-32 overflow-auto bg-danger/10 px-2.5 py-1.5 text-danger/90 whitespace-pre-wrap break-words">
              {oldText.split('\n').map((line) => `- ${line}`).join('\n')}
            </pre>
          )}
          {newText && (
            <pre className="max-h-32 overflow-auto bg-success/10 px-2.5 py-1.5 text-success/90 whitespace-pre-wrap break-words">
              {newText.split('\n').map((line) => `+ ${line}`).join('\n')}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}

function ListView({
  data,
  basePath,
  showSizes,
  filter,
}: {
  data: Record<string, unknown>;
  basePath: string;
  showSizes: boolean;
  filter?: string;
}): ReactNode {
  const [limit, setLimit] = useState(40);
  const dirs = Array.isArray(data.directories) ? data.directories.map((d) => text(d)).filter(Boolean) : [];
  const rawFiles = data.files;
  const files: Array<{ name: string; size: number | null }> = Array.isArray(rawFiles)
    ? rawFiles
        .map((item) => {
          if (isRecord(item)) return { name: text(item.name), size: numOf(item.size) };
          const name = text(item);
          return name ? { name, size: null } : null;
        })
        .filter((item): item is { name: string; size: number | null } => !!item && !!item.name)
    : [];

  const entries = [
    ...dirs.map((name) => ({ name, size: null as number | null, dir: true })),
    ...files.map((file) => ({ ...file, dir: false })),
  ];
  if (!entries.length) return null;

  const shown = entries.slice(0, limit);
  return (
    <div className="flex flex-col gap-1">
      {(basePath || text(data.pattern)) && (
        <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
          <span className="min-w-0 truncate font-mono" title={basePath}>
            {basePath}
          </span>
          {text(data.pattern) && <Pill>{text(data.pattern)}</Pill>}
          {filter && <Pill tone="accent">{filter}</Pill>}
          <span className="ml-auto tabular-nums">{entries.length}</span>
        </div>
      )}
      <div className="divide-y divide-separator/40 overflow-hidden rounded-lg border border-separator/50 bg-default/40">
        {shown.map((entry, index) => (
          <div key={`${entry.name}-${index}`} className="flex items-center gap-2 px-2 py-1 text-[11px]">
            <span className={entry.dir ? 'shrink-0 text-accent' : 'shrink-0 text-muted'}>
              {entry.dir ? DIR_ICON : FILE_ICON}
            </span>
            <span className="min-w-0 flex-1 truncate font-mono" title={entry.name}>
              {entry.name}
            </span>
            {showSizes && entry.size != null && (
              <span className="shrink-0 tabular-nums text-muted/70">{formatBytes(entry.size)}</span>
            )}
          </div>
        ))}
      </div>
      <ShowMore total={entries.length} shown={Math.min(limit, entries.length)} onMore={() => setLimit((v) => v + 80)} />
    </div>
  );
}

interface GrepHit {
  file: string;
  line: number;
  content: string;
}

function GrepView({ data }: { data: Record<string, unknown> }): ReactNode {
  const [limit, setLimit] = useState(30);
  const results = Array.isArray(data.results) ? data.results.map((r) => text(r)) : [];

  const groups = useMemo(() => {
    const map = new Map<string, GrepHit[]>();
    for (const row of results) {
      const match = row.match(/^(.+?):(\d+):\s?(.*)$/);
      const hit: GrepHit = match
        ? { file: match[1], line: Number(match[2]), content: match[3] }
        : { file: '', line: 0, content: row };
      const key = hit.file || '';
      if (!map.has(key)) map.set(key, []);
      map.get(key)!.push(hit);
    }
    return Array.from(map.entries());
  }, [results]);

  if (!results.length) return null;

  let budget = limit;
  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
        {text(data.pattern) && (
          <code className="rounded bg-default px-1.5 py-0.5 font-mono text-foreground/80">{text(data.pattern)}</code>
        )}
        <span>
          {t('file_matches', '{n} 处匹配').replace('{n}', String(numOf(data.match_count) ?? results.length))}
        </span>
        {data.truncated === true && <Pill tone="warning">{t('file_truncated', '已截断')}</Pill>}
      </div>
      <div className="flex flex-col gap-1.5">
        {groups.map(([file, hits]) => {
          const take = Math.max(0, Math.min(hits.length, budget));
          budget -= take;
          if (take === 0) return null;
          return (
            <ToolSection
              key={file || 'inline'}
              title={
                <span className="inline-flex items-center gap-1.5 font-mono normal-case text-foreground/80">
                  {FILE_ICON}
                  <span className="truncate">{file || t('file_unknown', '文件')}</span>
                </span>
              }
              right={<span className="text-[10px] tabular-nums">{hits.length}</span>}
            >
              <div className="flex flex-col">
                {hits.slice(0, take).map((hit, index) => (
                  <div key={index} className="flex gap-2 text-[11px] leading-5">
                    <span className="w-8 shrink-0 select-none text-right tabular-nums text-muted/50">{hit.line}</span>
                    <span className="min-w-0 flex-1 whitespace-pre-wrap break-all font-mono text-foreground/80">
                      {hit.content}
                    </span>
                  </div>
                ))}
              </div>
            </ToolSection>
          );
        })}
      </div>
      <ShowMore
        total={results.length}
        shown={Math.max(0, limit - budget)}
        onMore={() => setLimit((v) => v + 60)}
      />
    </div>
  );
}

export function FileView({ data, tool }: ToolViewProps): ReactNode {
  if (!isRecord(data)) return null;

  if (tool.name === 'read_file' && text(data.content)) return <ReadFileView data={data} />;
  if (tool.name === 'edit_file') return <EditFileView data={data} tool={tool} />;

  if (tool.name === 'write_file') {
    return (
      <div className="flex items-center gap-2 rounded-lg border border-success/25 bg-success/10 px-2.5 py-1.5 text-xs">
        <span className="text-success">{FILE_ICON}</span>
        <span className="min-w-0 flex-1 truncate font-mono" title={text(data.path)}>
          {text(data.path) || t('file_unknown', '文件')}
        </span>
        {numOf(data.size_bytes) != null && (
          <span className="shrink-0 tabular-nums text-muted">{formatBytes(numOf(data.size_bytes))}</span>
        )}
      </div>
    );
  }

  if (tool.name === 'list_files') {
    return <ListView data={data} basePath={text(data.path)} showSizes />;
  }
  if (tool.name === 'glob') {
    return <ListView data={data} basePath={text(data.base)} showSizes={false} filter={text(data.pattern)} />;
  }
  if (tool.name === 'grep') return <GrepView data={data} />;

  return null;
}
