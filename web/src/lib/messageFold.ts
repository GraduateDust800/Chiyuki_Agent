import type { MessagePart } from '../types';
import { t } from './i18n';

export type ToolNoun = 'command' | 'edit' | 'read' | 'search' | 'tool';

/**
 * Group tool names into the nouns used by the summary line. Only calls that
 * share one group get a specific noun (``5 次命令调用``); a mixed chain falls
 * back to the generic ``5 次工具调用``.
 */
const TOOL_NOUNS: Record<string, Exclude<ToolNoun, 'tool'>> = {
  execute_shell: 'command',
  execute_python_code: 'command',
  pip_install: 'command',
  edit_file: 'edit',
  write_file: 'edit',
  read_file: 'read',
  list_files: 'read',
  glob: 'read',
  grep: 'read',
  kb_read: 'read',
  web_search: 'search',
  fetch_webpage: 'search',
  search_web_images: 'search',
  search_memories: 'search',
  recall_all_memories: 'search',
  learning_search: 'search',
  search_archive: 'search',
  kb_search: 'search',
  kb_find: 'search',
};

const TOOL_NOUN_LABELS: Record<
  ToolNoun,
  {
    one: { key: string; fallback: string };
    other: { key: string; fallback: string };
  }
> = {
  command: {
    one: { key: 'message_fold_command_one', fallback: '{n} command call' },
    other: { key: 'message_fold_commands', fallback: '{n} command calls' },
  },
  edit: {
    one: { key: 'message_fold_edit_one', fallback: '{n} edit call' },
    other: { key: 'message_fold_edits', fallback: '{n} edit calls' },
  },
  read: {
    one: { key: 'message_fold_read_one', fallback: '{n} read call' },
    other: { key: 'message_fold_reads', fallback: '{n} read calls' },
  },
  search: {
    one: { key: 'message_fold_search_one', fallback: '{n} search call' },
    other: { key: 'message_fold_searches', fallback: '{n} search calls' },
  },
  tool: {
    one: { key: 'message_fold_tool_one', fallback: '{n} tool call' },
    other: { key: 'message_fold_tools', fallback: '{n} tool calls' },
  },
};

export interface FoldPlan {
  /** Index of the first part that stays visible (the current step). */
  tailStart: number;
  /** Collapsed chat bubbles (intermediate answers and stickers). */
  messageCount: number;
  /** Collapsed tool cards. */
  toolCount: number;
  /** Noun for the tool counter; ``tool`` when the chain mixes categories. */
  toolNoun: ToolNoun;
}

function nounOf(name: string): ToolNoun {
  return TOOL_NOUNS[name] || 'tool';
}

/** A visible chat bubble: non-empty answer text or a sticker. */
function isBubble(part: MessagePart): boolean {
  return (
    part.type === 'sticker' ||
    (part.type === 'answer' && part.text.trim().length > 0)
  );
}

/**
 * Decide what belongs behind the fold summary right now.
 *
 * Everything before the trailing reply (the last run of answer/sticker parts
 * after the newest tool call) is folded, while the current answer or tool card
 * stays in view. There is no count threshold: as soon as any history exists, it
 * is folded, and later steps keep accumulating there. This runs on every
 * update, so the fold grows while the turn is still streaming instead of
 * waiting for it to finish.
 *
 * Returns ``null`` when there is nothing to fold yet: no tool has appeared, or
 * no trailing reply to keep visible.
 */
export function planFold(parts: MessagePart[]): FoldPlan | null {
  if (parts.length < 2) return null;

  let lastTool = -1;
  for (let i = parts.length - 1; i >= 0; i -= 1) {
    if (parts[i].type === 'tool') {
      lastTool = i;
      break;
    }
  }
  if (lastTool < 0) return null;

  // Keep the trailing reply. While a tool is still the newest part (streaming,
  // queued or running), keep that card visible so the fold never hides the
  // current step.
  let tailStart = -1;
  for (let i = lastTool + 1; i < parts.length; i += 1) {
    if (isBubble(parts[i])) {
      tailStart = i;
      break;
    }
  }
  if (tailStart < 0) tailStart = parts.length - 1;
  if (tailStart <= 0) return null;

  const folded = parts.slice(0, tailStart);
  const tools = folded.filter((part) => part.type === 'tool');
  const messageCount = folded.filter(isBubble).length;
  const nouns = new Set(tools.map((part) => nounOf(part.name)));
  const toolNoun: ToolNoun = nouns.size === 1 ? [...nouns][0] : 'tool';

  return { tailStart, messageCount, toolCount: tools.length, toolNoun };
}

/** ``3 条消息, 8 次阅读调用`` — localized summary shown on the toggle. */
export function foldSummary(plan: FoldPlan): string {
  const chunks: string[] = [];
  if (plan.messageCount > 0) {
    const label =
      plan.messageCount === 1
        ? { key: 'message_fold_message_one', fallback: '{n} message' }
        : { key: 'message_fold_messages', fallback: '{n} messages' };
    chunks.push(t(label.key, label.fallback).replace('{n}', String(plan.messageCount)));
  }
  const labels = TOOL_NOUN_LABELS[plan.toolNoun];
  if (plan.toolCount > 0) {
    const label = plan.toolCount === 1 ? labels.one : labels.other;
    chunks.push(t(label.key, label.fallback).replace('{n}', String(plan.toolCount)));
  }
  return chunks.join(t('message_fold_separator', ', '));
}
