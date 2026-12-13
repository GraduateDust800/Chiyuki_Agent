import { useState, type ReactNode } from 'react';
import { useApp } from '../../store/AppContext';
import { t } from '../../lib/i18n';
import { todoStats } from '../../lib/todo';
import { TodoChecklist, TodoProgress } from './TodoCard';

/**
 * Slim, always-visible strip above the conversation that mirrors the agent's
 * live todo list. It is fed by ``todo_write`` tool events, so it updates the
 * moment the model revises its plan.
 */
export function TodoProgressBar(): ReactNode {
  const { todos } = useApp();
  const [open, setOpen] = useState(false);

  if (!todos.length) return null;

  const stats = todoStats(todos);
  const current = todos.find((item) => item.status === 'in_progress');

  return (
    <div className="border-b border-separator/70 bg-surface/60 px-4 py-2 backdrop-blur-xl">
      <div className="mx-auto w-full max-w-3xl">
        <button
          type="button"
          className="flex w-full items-center gap-2 text-left text-xs"
          onClick={() => setOpen((v) => !v)}
        >
          <span className="text-accent">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M9 11l3 3L22 4" />
              <path d="M21 12v7a2 2 0 01-2 2H5a2 2 0 01-2-2V5a2 2 0 012-2h11" />
            </svg>
          </span>
          <span className="shrink-0 font-semibold">{t('todo_progress', 'Task progress')}</span>
          {current && (
            <span className="min-w-0 flex-1 truncate text-muted">· {current.content}</span>
          )}
          {!current && <span className="flex-1" />}
          <span className="shrink-0 tabular-nums text-muted">
            {stats.completed}/{stats.total}
          </span>
          <span className={`chevron shrink-0 text-muted ${open ? 'open' : ''}`}>▶</span>
        </button>
        <div className="mt-1.5">
          <TodoProgress items={todos} />
        </div>
        {open && (
          <div className="mt-2 animate-pop-in">
            <TodoChecklist items={todos} maxHeight={260} />
          </div>
        )}
      </div>
    </div>
  );
}
