import { useMemo, useState, type ReactNode } from 'react';
import { t } from '../../../lib/i18n';
import { Pill, type ToolViewProps } from './shared';

/**
 * ``recall_archive`` / ``search_archive`` answer with plain-text transcripts.
 *
 * recall:  ``[原话档案] 2026-11-23 · qq:group:1`` then ``## 19:18`` blocks of
 *          ``- [19:18:02] 名字(id): 内容``.
 * search:  ``[原话档案检索] 关键词: x · 命中 N 段`` then
 *          ``- 2026-11-23 19:18 · scope`` blocks.
 */

interface Message {
  time: string;
  who: string;
  body: string;
}

interface Section {
  stamp: string;
  lines: Message[];
}

interface Parsed {
  title: string;
  subtitle: string;
  sections: Section[];
  note: string;
}

const MSG_RE = /^-\s+\[(\d{2}:\d{2}(?::\d{2})?)\]\s*([^:]+):\s*(.*)$/;

export function parseArchive(raw: string): Parsed {
  const lines = raw.split('\n');
  let title = '';
  let subtitle = '';
  let note = '';
  const sections: Section[] = [];
  let current: Section | null = null;

  for (const rawLine of lines) {
    const line = rawLine.trimEnd();
    const trimmed = line.trim();
    if (!trimmed) continue;

    if (trimmed.startsWith('[原话档案检索]')) {
      title = t('tool_archive_search', '原话检索');
      subtitle = trimmed.replace('[原话档案检索]', '').trim();
      continue;
    }
    if (trimmed.startsWith('[原话档案]')) {
      title = t('tool_archive_recall', '原话回想');
      subtitle = trimmed.replace('[原话档案]', '').trim();
      continue;
    }
    if (trimmed.startsWith('## ')) {
      current = { stamp: trimmed.slice(3).trim(), lines: [] };
      sections.push(current);
      continue;
    }
    // search format block marker: ``- 2026-11-23 19:18 · scope``
    const blockHead = trimmed.match(/^-\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})\s*·\s*(.*)$/);
    if (blockHead) {
      current = { stamp: blockHead[1], lines: [] };
      sections.push(current);
      continue;
    }
    const msg = trimmed.match(MSG_RE);
    if (msg && current) {
      current.lines.push({ time: msg[1], who: msg[2].trim(), body: msg[3] });
      continue;
    }
    if (current) {
      const last = current.lines[current.lines.length - 1];
      if (last) last.body = `${last.body}\n${trimmed}`;
      else current.lines.push({ time: '', who: '', body: trimmed });
    } else if (!note) {
      note = raw.trim();
    }
  }

  return { title, subtitle, sections, note };
}

export function ArchiveView({ raw }: ToolViewProps): ReactNode {
  const parsed = useMemo(() => parseArchive(raw), [raw]);
  const [limit, setLimit] = useState(80);
  const total = parsed.sections.reduce((sum, section) => sum + section.lines.length, 0);

  if (!parsed.sections.length) {
    return (
      <div className="whitespace-pre-wrap break-words rounded-lg border border-separator/60 bg-default/50 px-2.5 py-1.5 text-xs text-muted">
        {parsed.note || raw.trim()}
      </div>
    );
  }

  let budget = limit;
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
        <Pill tone="accent">{parsed.title}</Pill>
        {parsed.subtitle && <span className="min-w-0 truncate">{parsed.subtitle}</span>}
        <span className="ml-auto shrink-0 tabular-nums">
          {t('tool_archive_count', '{n} 条').replace('{n}', String(total))}
        </span>
      </div>

      {parsed.sections.map((section, index) => {
        const take = Math.max(0, Math.min(section.lines.length, budget));
        budget -= take;
        if (take === 0) return null;
        return (
          <div key={`${section.stamp}-${index}`} className="overflow-hidden rounded-lg border border-separator/60 bg-default/40">
            {section.stamp && (
              <div className="border-b border-separator/40 px-2.5 py-1 font-mono text-[10px] uppercase tracking-wide text-muted">
                {section.stamp}
              </div>
            )}
            <div className="flex flex-col divide-y divide-separator/30">
              {section.lines.slice(0, take).map((message, messageIndex) => (
                <div key={messageIndex} className="flex flex-col gap-0.5 px-2.5 py-1.5 sm:flex-row sm:items-baseline sm:gap-2">
                  {message.who && (
                    <span className="shrink-0 text-[11px] font-medium text-accent/90">{message.who}</span>
                  )}
                  <span className="min-w-0 flex-1 whitespace-pre-wrap break-words text-[11px] leading-[1.6] text-foreground/80">
                    {message.body}
                  </span>
                  {message.time && (
                    <span className="shrink-0 font-mono text-[10px] tabular-nums text-muted/60">{message.time}</span>
                  )}
                </div>
              ))}
            </div>
          </div>
        );
      })}

      {total > limit && (
        <button
          type="button"
          onClick={() => setLimit((value) => value + 160)}
          className="w-full rounded-lg px-2 py-1 text-[11px] font-medium text-accent transition hover:bg-accent/10"
        >
          {t('tool_show_more', '显示其余 {n} 项').replace('{n}', String(total - limit))}
        </button>
      )}
    </div>
  );
}
