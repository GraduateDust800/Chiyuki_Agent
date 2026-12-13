import { useMemo, type ReactNode } from 'react';
import { t } from '../../../lib/i18n';
import { Pill, ToolSection, type ToolViewProps } from './shared';

/**
 * ``load_tools`` answers with plain text, not JSON: a "Loaded for the next
 * step" line followed by ``owner`` groups of ``- name(args) — description``
 * entries (see ``src/tool_discovery.py::format_load_result``). This parses that
 * layout so the card can show the hits instead of a wall of monospace.
 */

interface ToolHit {
  name: string;
  params: string;
  description: string;
}

interface ToolGroup {
  label: string;
  hits: ToolHit[];
}

export interface ParsedToolSearch {
  loaded: string[];
  groups: ToolGroup[];
  note: string;
}

const META_PREFIXES = [
  'Their full parameter schema',
  'Tool details are below',
  'No tool was loaded.',
  'If these are not the tools you need',
];

export function parseToolSearch(raw: string): ParsedToolSearch {
  const loaded: string[] = [];
  const groups: ToolGroup[] = [];
  let note = '';
  let current: ToolGroup | null = null;

  for (const line of raw.split('\n')) {
    const trimmed = line.trim();
    if (!trimmed) continue;

    if (trimmed.startsWith('Loaded for the next step:')) {
      const body = trimmed.slice('Loaded for the next step:'.length).trim().replace(/\.$/, '');
      for (const item of body.split(',')) {
        const name = item.trim();
        if (name) loaded.push(name);
      }
      continue;
    }

    // Failure / no-match answers are a single readable sentence.
    if (trimmed.startsWith('No tool matched') || trimmed.startsWith('Already in your tool list')) {
      note = trimmed;
      continue;
    }
    if (META_PREFIXES.some((prefix) => trimmed.startsWith(prefix))) continue;

    // ``- name(a: str, b?: int) — description`` (params may be absent).
    const withParams = trimmed.match(/^-\s+([^\s(]+)\(([^)]*)\)(?:\s+—\s+(.*))?$/);
    if (withParams) {
      if (!current) {
        current = { label: '', hits: [] };
        groups.push(current);
      }
      current.hits.push({
        name: withParams[1],
        params: withParams[2].trim(),
        description: (withParams[3] || '').trim(),
      });
      continue;
    }

    // ``- name — description`` for tools without parameters.
    const bare = trimmed.match(/^-\s+([A-Za-z_][\w.-]*)(?:\s+—\s+(.*))?$/);
    if (bare && !trimmed.includes(' (')) {
      if (!current) {
        current = { label: '', hits: [] };
        groups.push(current);
      }
      current.hits.push({ name: bare[1], params: '', description: (bare[2] || '').trim() });
      continue;
    }

    // ``  - param (type; required)`` lines only appear in verbose results.
    if (line.startsWith(' ') || trimmed.startsWith('(')) continue;

    // Anything else at column 0 is an owner / namespace label.
    current = { label: trimmed, hits: [] };
    groups.push(current);
  }

  return {
    loaded,
    groups: groups.filter((group) => group.label || group.hits.length > 0),
    note,
  };
}

export function ToolSearchView({ raw }: ToolViewProps): ReactNode {
  const parsed = useMemo(() => parseToolSearch(raw), [raw]);
  const total = parsed.groups.reduce((sum, group) => sum + group.hits.length, 0);

  if (!parsed.loaded.length && !total && !parsed.note) {
    return <div className="whitespace-pre-wrap break-words text-xs text-muted">{raw.trim()}</div>;
  }

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
        {parsed.loaded.length > 0 && (
          <span className="text-muted">{t('tool_search_loaded', '已载入')}</span>
        )}
        {parsed.loaded.map((name) => (
          <Pill key={name} tone="success">
            {name}
          </Pill>
        ))}
        {!parsed.loaded.length && total > 0 && (
          <Pill tone="accent">
            {t('tool_search_candidates', '{n} 个候选').replace('{n}', String(total))}
          </Pill>
        )}
      </div>

      {parsed.note && (
        <div className="rounded-lg border border-separator/60 bg-default/50 px-2.5 py-1.5 text-[11px] leading-[1.6] text-muted">
          {parsed.note}
        </div>
      )}

      {parsed.groups.map((group, index) => (
        <ToolSection
          key={`${group.label}-${index}`}
          title={group.label || t('tool_search_matches', '匹配结果')}
          right={group.hits.length > 0 ? <span className="tabular-nums">{group.hits.length}</span> : undefined}
        >
          <div className="flex flex-col">
            {group.hits.map((hit) => (
              <div
                key={hit.name}
                className="flex flex-col gap-0.5 rounded-md px-1.5 py-1 transition hover:bg-surface-hover"
              >
                <div className="flex min-w-0 flex-wrap items-baseline gap-1.5">
                  <code className="shrink-0 font-mono text-[11px] font-medium text-foreground/90">
                    {hit.name}
                  </code>
                  {hit.params && (
                    <span
                      className="min-w-0 truncate font-mono text-[10px] text-muted/70"
                      title={hit.params}
                    >
                      {hit.params}
                    </span>
                  )}
                </div>
                {hit.description && (
                  <span className="text-[11px] leading-[1.55] text-muted">{hit.description}</span>
                )}
              </div>
            ))}
          </div>
        </ToolSection>
      ))}
    </div>
  );
}
