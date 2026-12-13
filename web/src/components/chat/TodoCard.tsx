import { useMemo, useState, type ReactNode } from 'react';
import { Chip } from '@heroui/react';
import { t } from '../../lib/i18n';
import { todoStats, todosFromTool } from '../../lib/todo';
import type { TodoItem, TodoPriority, TodoStatus, ToolCall } from '../../types';

export function TodoStatusIcon({ status }: { status: TodoStatus }): ReactNode {
  if (status === 'completed') {
    return (
      <span className="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-success/15 text-success">
        <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3.5">
          <polyline points="20 6 9 17 4 12" />
        </svg>
      </span>
    );
  }
  if (status === 'in_progress') {
    return (
      <span className="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center text-accent">
        <svg className="animate-spin" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
          <path d="M21 12a9 9 0 11-6.219-8.56" strokeLinecap="round" />
        </svg>
      </span>
    );
  }
  return (
    <span className="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center text-muted/60">
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
        <circle cx="12" cy="12" r="9" />
      </svg>
    </span>
  );
}

function PriorityTag({ priority }: { priority: TodoPriority }): ReactNode {
  const styles: Record<TodoPriority, string> = {
    high: 'bg-danger/15 text-danger',
    medium: 'bg-default text-muted',
    low: 'bg-default text-muted',
  };
  const label = priority === 'high'
    ? t('todo_priority_high', 'High')
    : priority === 'low'
      ? t('todo_priority_low', 'Low')
      : t('todo_priority_medium', 'Medium');
  return (
    <span className={`shrink-0 rounded-md px-1.5 py-0.5 text-[10px] font-medium leading-none ${styles[priority]}`}>
      {label}
    </span>
  );
}

export function TodoChecklist({ items, maxHeight }: { items: TodoItem[]; maxHeight?: number }): ReactNode {
  if (!items.length) {
    return <div className="px-1 py-1.5 text-xs text-muted">{t('todo_empty', 'No tasks')}</div>;
  }
  return (
    <ul
      className="flex flex-col gap-0.5 overflow-y-auto"
      style={maxHeight ? { maxHeight } : undefined}
    >
      {items.map((item) => (
        <li
          key={item.id}
          className={`flex items-start gap-2 rounded-lg px-2 py-1 text-sm ${
            item.status === 'in_progress' ? 'bg-accent/10' : ''
          }`}
        >
          <TodoStatusIcon status={item.status} />
          <span
            className={`min-w-0 flex-1 break-words ${
              item.status === 'completed' ? 'text-muted line-through' : ''
            }`}
          >
            {item.content}
          </span>
          {item.priority !== 'medium' && <PriorityTag priority={item.priority} />}
        </li>
      ))}
    </ul>
  );
}

export function TodoProgress({ items }: { items: TodoItem[] }): ReactNode {
  const stats = todoStats(items);
  const live = items.some((item) => item.status === 'in_progress');
  return (
    <div className="flex items-center gap-2">
      <div className="h-1.5 min-w-0 flex-1 overflow-hidden rounded-full bg-default">
        <div
          className={`h-full rounded-full bg-success transition-all duration-500 ${live ? 'progress-live' : ''}`}
          style={{ width: `${stats.percent}%` }}
        />
      </div>
      <span className="shrink-0 text-[11px] font-medium tabular-nums text-muted">
        {stats.completed}/{stats.total}
      </span>
    </div>
  );
}

export function TodoCard({ tool }: { tool: ToolCall }): ReactNode {
  const [open, setOpen] = useState(true);
  const items = useMemo(
    () => todosFromTool(tool.name, tool.args, tool.output) ?? [],
    [tool.name, tool.args, tool.output],
  );
  const stats = todoStats(items);

  return (
    <div className="my-2 overflow-hidden rounded-2xl border border-border bg-surface shadow-sm">
      <button
        type="button"
        className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm transition hover:bg-surface-hover"
        onClick={() => setOpen((v) => !v)}
      >
        <span className="text-accent">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <path d="M9 11l3 3L22 4" />
            <path d="M21 12v7a2 2 0 01-2 2H5a2 2 0 01-2-2V5a2 2 0 012-2h11" />
          </svg>
        </span>
        <span className="flex-1 truncate font-medium">{t('todo_title', 'Tasks')}</span>
        <span className="text-[11px] font-medium tabular-nums text-muted">
          {stats.completed}/{stats.total}
        </span>
        <Chip size="sm" color={tool.status === 'done' ? 'success' : 'warning'} variant="soft">
          {tool.status === 'queued'
            ? t('tool_queued', 'Queued')
            : tool.status === 'done'
              ? t('tool_done', 'Done')
              : t('tool_running', 'Running...')}
        </Chip>
        <span className={`chevron text-muted ${open ? 'open' : ''}`}>▶</span>
      </button>
      {open && (
        <div className="animate-pop-in border-t border-separator px-2 py-2">
          {items.length > 0 && (
            <div className="mb-1.5 px-1">
              <TodoProgress items={items} />
            </div>
          )}
          <TodoChecklist items={items} maxHeight={320} />
        </div>
      )}
    </div>
  );
}
