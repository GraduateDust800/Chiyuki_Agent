import { useState, type ReactNode } from 'react';
import { t } from '../../../lib/i18n';
import { CodeBlock } from './shared';

function Primitive({ value }: { value: unknown }): ReactNode {
  if (value === null) return <span className="text-muted">null</span>;
  if (value === undefined) return <span className="text-muted">undefined</span>;
  if (typeof value === 'string') {
    const short = value.length > 400;
    return (
      <span className="whitespace-pre-wrap break-all text-success">
        "{short ? `${value.slice(0, 400)}…` : value}"
      </span>
    );
  }
  if (typeof value === 'number') return <span className="text-accent">{String(value)}</span>;
  if (typeof value === 'boolean') return <span className="text-warning">{String(value)}</span>;
  return <span className="text-muted">{String(value)}</span>;
}

function JsonNode({
  label,
  value,
  depth,
  expandDepth,
  isLast,
}: {
  label?: string;
  value: unknown;
  depth: number;
  expandDepth: number;
  isLast: boolean;
}): ReactNode {
  const isObject = !!value && typeof value === 'object';
  const [open, setOpen] = useState(depth < expandDepth);

  if (!isObject) {
    return (
      <div className="flex gap-1.5">
        {label != null && <span className="shrink-0 text-foreground/60">{label}:</span>}
        <Primitive value={value} />
        {!isLast && <span className="text-muted/40">,</span>}
      </div>
    );
  }

  const entries = Array.isArray(value)
    ? value.map((item, index) => [String(index), item] as const)
    : Object.entries(value as Record<string, unknown>);
  const isArray = Array.isArray(value);
  const brackets = isArray ? ['[', ']'] : ['{', '}'];
  const preview = isArray
    ? `Array(${entries.length})`
    : `{${entries.length}}`;

  return (
    <div>
      <div className="flex items-center gap-1">
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className="flex items-center gap-1 rounded px-0.5 text-left transition hover:bg-surface-hover"
        >
          <span className={`text-[9px] text-muted transition-transform ${open ? 'rotate-90' : ''}`}>▶</span>
          {label != null && <span className="text-foreground/60">{label}:</span>}
          <span className="text-muted">{preview}</span>
        </button>
        {!isLast && !open && <span className="text-muted/40">,</span>}
      </div>
      {open && (
        <div className="ml-2.5 border-l border-separator/50 pl-2.5">
          {entries.length === 0 && <div className="text-muted/60">{isArray ? '[]' : '{}'}</div>}
          {entries.slice(0, 200).map(([key, item], index) => (
            <JsonNode
              key={key}
              label={isArray ? undefined : key}
              value={item}
              depth={depth + 1}
              expandDepth={expandDepth}
              isLast={index === Math.min(entries.length, 200) - 1}
            />
          ))}
          {entries.length > 200 && (
            <div className="text-muted/60">
              {t('tool_more_items', '… {n} more items').replace('{n}', String(entries.length - 200))}
            </div>
          )}
          <div className="text-muted/40">{brackets[1]}</div>
        </div>
      )}
    </div>
  );
}

/** Recursive, collapsible JSON viewer used whenever nothing better matches. */
export function JsonView({ data, raw }: { data: unknown; raw: string }): ReactNode {
  if (data == null || typeof data !== 'object') {
    return <CodeBlock code={raw || 'null'} language="" maxHeight={260} />;
  }
  return (
    <div className="overflow-auto rounded-lg border border-separator/50 bg-default/60 px-2.5 py-2 font-mono text-[12px] leading-[1.6]">
      <JsonNode value={data} depth={0} expandDepth={2} isLast />
    </div>
  );
}
