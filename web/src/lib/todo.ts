import type { TodoItem, TodoPriority, TodoStatus } from '../types';

const STATUSES: TodoStatus[] = ['pending', 'in_progress', 'completed'];
const PRIORITIES: TodoPriority[] = ['high', 'medium', 'low'];

export function isTodoTool(name: string): boolean {
  return name === 'todo_write' || name === 'todo_read';
}

function coerceStatus(value: unknown): TodoStatus {
  const status = String(value ?? 'pending') as TodoStatus;
  return STATUSES.includes(status) ? status : 'pending';
}

function coercePriority(value: unknown): TodoPriority {
  const priority = String(value ?? 'medium') as TodoPriority;
  return PRIORITIES.includes(priority) ? priority : 'medium';
}

/** Coerce an arbitrary list of records into well-formed :type:`TodoItem`s. */
export function normalizeTodos(raw: unknown): TodoItem[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((item): item is Record<string, unknown> => !!item && typeof item === 'object')
    .map((item, index) => ({
      id: String(item.id ?? index),
      content: String(item.content ?? '').trim(),
      status: coerceStatus(item.status),
      priority: coercePriority(item.priority),
    }))
    .filter((item) => item.content.length > 0);
}

/** Parse the full list carried by a ``todo_write`` tool call. */
export function parseTodoArgs(args: unknown): TodoItem[] {
  let obj: unknown = args;
  if (typeof obj === 'string') {
    try {
      obj = JSON.parse(obj);
    } catch {
      return [];
    }
  }
  if (!obj || typeof obj !== 'object') return [];
  return normalizeTodos((obj as Record<string, unknown>).todos);
}

// One rendered line from the todo plugin: ``[ ] id content`` / ``[~] ...``
// with an optional trailing priority marker (``!`` high, ``·`` low).
const LINE_RE = /^\s*\[([ x~])\]\s*(?:(\S+)\s+)?(.*?)(?:\s+([!·]))?\s*$/;

/** Parse the plain-text rendering returned by ``todo_read`` / ``todo_write``. */
export function parseTodoOutput(output: unknown): TodoItem[] {
  if (typeof output !== 'string') return [];
  const items: TodoItem[] = [];
  for (const line of output.split('\n')) {
    const match = line.match(LINE_RE);
    if (!match) continue;
    const content = (match[3] || '').trim();
    if (!content) continue;
    const mark = match[1];
    items.push({
      id: match[2] || String(items.length),
      content,
      status: mark === 'x' ? 'completed' : mark === '~' ? 'in_progress' : 'pending',
      priority: match[4] === '!' ? 'high' : match[4] === '·' ? 'low' : 'medium',
    });
  }
  return items;
}

/** Extract the todo list a tool part represents, or ``null`` when it is not one. */
export function todosFromTool(name: string, args: unknown, output?: string): TodoItem[] | null {
  if (name === 'todo_write') return parseTodoArgs(args);
  if (name === 'todo_read') return parseTodoOutput(output);
  return null;
}

export interface TodoStats {
  total: number;
  completed: number;
  inProgress: number;
  percent: number;
}

export function todoStats(items: TodoItem[]): TodoStats {
  const total = items.length;
  const completed = items.filter((item) => item.status === 'completed').length;
  const inProgress = items.filter((item) => item.status === 'in_progress').length;
  const percent = total ? Math.round((completed / total) * 100) : 0;
  return { total, completed, inProgress, percent };
}
