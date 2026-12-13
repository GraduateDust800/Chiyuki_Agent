import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useReducer,
  useRef,
  type ReactNode,
} from 'react';
import { socket } from '../lib/socket';
import { t } from '../lib/i18n';
import { showToast } from '../lib/toast';
import { getServerControlState } from '../lib/serverControl';
import { sessionStoreKey } from '../lib/auth';
import { stripFileContents } from '../lib/files';
import { parseTodoArgs, normalizeTodos } from '../lib/todo';
import { containsReplyMarker, splitAnswerPart, splitAnswerParts } from '../lib/messageSplit';
import type {
  AskCardData,
  AssistantMessage,
  AttachmentRecord,
  ChatMessage,
  HistoryMessage,
  LiveTurnSnapshot,
  MessagePart,
  ModeInfo,
  ModelPresetSummary,
  EffectiveModelSummary,
  QueuedMessage,
  SessionSummary,
  StatePayload,
  ThinkingBlock,
  TodoItem,
  VersionInfo,
  WorkspaceSummary,
} from '../types';

export function uid(): string {
  try {
    return crypto.randomUUID();
  } catch {
    return String(Date.now()) + Math.random().toString(16).slice(2);
  }
}

function emptyThinking() {
  return { active: false, done: false, elapsedMs: 0, startedAt: null, blocks: [] as ThinkingBlock[] };
}

function newAssistant(): AssistantMessage {
  return {
    kind: 'assistant',
    id: uid(),
    thinking: emptyThinking(),
    parts: [],
    done: false,
  };
}

function stripExtraHeadings(text: string): string {
  return text
    .split('\n')
    .filter((line) => !/^\s*#{1,6}\s/.test(line))
    .join('\n')
    .trim();
}

function formatThinking(raw: string): Pick<ThinkingBlock, 'title' | 'content' | 'raw'> {
  let title = '';
  let content = (raw || '').trim();
  const headingMatch = content.match(/^##\s+(.+)$/m);
  if (headingMatch) {
    title = headingMatch[1];
    content = content.replace(headingMatch[0], '').trim();
    content = stripExtraHeadings(content);
  }
  return { title, content, raw };
}

/** Extract the compaction summary a context_compactor system message carries. */
function parseCompactionNotice(content: string): { text: string; count: number } | null {
  if (!content || !content.includes('conversation_summary')) return null;
  const match = content.match(
    /<conversation_summary[^>]*messages="(\d+)"[^>]*>([\s\S]*?)<\/conversation_summary>/i,
  );
  const text = (match ? match[2] : content.replace(/<[^>]+>/g, '')).trim();
  if (!text) return null;
  return { text, count: match ? Number(match[1]) : 0 };
}

/**
 * All conversations are kept side by side, keyed by session id. A turn that is
 * still streaming keeps updating its own session even while the user is
 * looking at another one, so switching back shows the live progress instead of
 * an empty pane. ``messages`` / ``processing`` are derived views of the
 * currently selected session and are exposed on the context for consumers.
 */
export interface AppState {
  connected: boolean;
  workspaces: WorkspaceSummary[];
  sessions: SessionSummary[];
  modes: ModeInfo[];
  defaultModeId: string;
  modelPresets: ModelPresetSummary[];
  activeModelId: string;
  defaultWorkspaceId: string | null;
  currentSessionId: string | null;
  currentWorkspaceId: string | null;
  pendingWorkspaceId: string | null;
  messagesBySession: Record<string, ChatMessage[]>;
  processingBySession: Record<string, boolean>;
  /** Prompts typed while a turn runs; the server sends them once it ends. */
  queueBySession: Record<string, QueuedMessage[]>;
  /** How many prompts may wait per session (server-side setting). */
  queueLimit: number;
  panelOpen: boolean;
  homeDir: string | null;
  composerDraft: string;
  todos: TodoItem[];
}

const initialState: AppState = {
  connected: false,
  workspaces: [],
  sessions: [],
  modes: [],
  defaultModeId: 'build',
  modelPresets: [],
  activeModelId: '',
  defaultWorkspaceId: null,
  currentSessionId: null,
  currentWorkspaceId: null,
  pendingWorkspaceId: null,
  messagesBySession: {},
  processingBySession: {},
  queueBySession: {},
  queueLimit: 5,
  panelOpen: false,
  homeDir: null,
  composerDraft: '',
  todos: [],
};

type SessionArg = { sessionId?: string | null };

type Action =
  | { type: 'SET_STATE'; data: StatePayload }
  | { type: 'SET_SESSIONS'; sessions: SessionSummary[] }
  | { type: 'SET_MODES'; modes: ModeInfo[]; defaultModeId?: string }
  | { type: 'SET_MODEL_PRESETS'; presets: ModelPresetSummary[]; activeModelId?: string }
  | { type: 'SET_SESSION_MODEL'; sessionId: string; modelId: string; effectiveModel?: EffectiveModelSummary | null }
  | { type: 'SET_SESSION_MODE'; sessionId: string; mode: string }
  | { type: 'SET_SESSION_STREAM'; sessionId: string; enabled: boolean }
  | { type: 'SET_SESSION_DIGEST'; sessionId: string; enabled: boolean }
  | { type: 'SET_WORKSPACES'; workspaces: WorkspaceSummary[] }
  | { type: 'SET_CURRENT'; sessionId: string | null; workspaceId: string | null }
  | { type: 'SET_PENDING_WORKSPACE'; workspaceId: string | null }
  | { type: 'SET_CONNECTED'; value: boolean }
  | ({ type: 'SET_PROCESSING'; value: boolean } & SessionArg)
  | { type: 'SET_SESSION_RUNNING'; sessionId: string; running: boolean }
  | { type: 'SET_PANEL_OPEN'; value: boolean }
  | { type: 'SET_HOME'; path: string }
  | ({ type: 'CLEAR_SESSION' } & SessionArg)
  | { type: 'REMOVE_SESSION'; sessionId: string }
  | ({ type: 'LOAD_HISTORY'; history: HistoryMessage[] } & SessionArg)
  | ({ type: 'COMPANION_MESSAGE'; text: string; history?: HistoryMessage[]; sleeping?: boolean } & SessionArg)
  | ({ type: 'SYNC_LIVE'; history: HistoryMessage[]; live: LiveTurnSnapshot } & SessionArg)
  | ({ type: 'ADD_USER'; text: string; attachments: AttachmentRecord[] } & SessionArg)
  | ({ type: 'ADD_ASSISTANT' } & SessionArg)
  | ({ type: 'THINKING_START' } & SessionArg)
  | ({ type: 'THINKING_BLOCK'; step: number; summary: string } & SessionArg)
  | ({ type: 'THINKING_CHUNK'; step: number; text: string } & SessionArg)
  | ({ type: 'THINKING_END' } & SessionArg)
  | ({ type: 'ANSWER_START' } & SessionArg)
  | ({ type: 'ANSWER_CHUNK'; text: string } & SessionArg)
  | ({ type: 'ANSWER_END' } & SessionArg)
  | ({ type: 'TOOL_STREAMING'; id: string; name: string } & SessionArg)
  | ({ type: 'TOOL_READY'; id: string; name?: string } & SessionArg)
  | ({ type: 'TOOL_ARGS'; id: string; text: string } & SessionArg)
  | ({ type: 'TOOL_OUTPUT'; id: string; text: string } & SessionArg)
  | ({ type: 'TOOL_EXEC'; id: string; name: string; args: unknown } & SessionArg)
  | ({ type: 'TOOL_RESULT'; id: string; name?: string; output: string } & SessionArg)
  | ({ type: 'ASK_START'; ask: AskCardData } & SessionArg)
  | ({ type: 'ASK_ANSWERED'; id: string; answer: string } & SessionArg)
  | ({ type: 'MESSAGE_COMPLETE' } & SessionArg)
  | ({ type: 'FINALIZE_MESSAGE'; content: string; attachments?: AttachmentRecord[] } & SessionArg)
  | ({ type: 'COMPACTION_NOTICE'; summary: string; removed: number; remaining: number } & SessionArg)
  | ({ type: 'SET_TODOS'; todos: TodoItem[] })
  | ({ type: 'RERUN_FROM_TURN'; turnIndex: number; text?: string } & SessionArg)
  | ({ type: 'SET_VERSION_INFO'; versions: VersionInfo[] } & SessionArg)
  | ({
      type: 'SET_VERSION_TEXT';
      assistantIndex: number;
      content: string;
      attachments: AttachmentRecord[];
      versionCount?: number;
      versionIndex?: number;
    } & SessionArg)
  | ({ type: 'REGENERATE_START' } & SessionArg)
  | ({ type: 'MESSAGE_INTERRUPTED'; resumable: boolean } & SessionArg)
  | ({ type: 'CONTINUE_START' } & SessionArg)
  | { type: 'SET_QUEUE'; sessionId: string; items: QueuedMessage[]; max?: number }
  | { type: 'SET_COMPOSER_DRAFT'; value: string };

function lastAssistantIndex(messages: ChatMessage[]): number {
  for (let i = messages.length - 1; i >= 0; i--) {
    if (messages[i].kind === 'assistant') return i;
  }
  return -1;
}

/** Resolve the session an action targets, falling back to the current one. */
function resolveSessionId(state: AppState, sessionId?: string | null): string | null {
  return sessionId || state.currentSessionId;
}

function messagesOf(state: AppState, sid: string | null): ChatMessage[] {
  if (!sid) return [];
  return state.messagesBySession[sid] || [];
}

function withMessages(state: AppState, sid: string | null, messages: ChatMessage[]): AppState {
  if (!sid) return state;
  return { ...state, messagesBySession: { ...state.messagesBySession, [sid]: messages } };
}

function withProcessing(state: AppState, sid: string | null, value: boolean): AppState {
  if (!sid) return state;
  return { ...state, processingBySession: { ...state.processingBySession, [sid]: value } };
}

function mutateSession(
  state: AppState,
  sid: string | null,
  fn: (m: AssistantMessage) => AssistantMessage,
): AppState {
  const messages = messagesOf(state, sid);
  const idx = lastAssistantIndex(messages);
  if (idx < 0) return state;
  const next = messages.slice();
  next[idx] = fn(next[idx] as AssistantMessage);
  return withMessages(state, sid, next);
}

/** Version count/index of one stored reply, or null when there is only one. */
function versionOf(user: HistoryMessage | null): { count: number; index: number } | null {
  const count = user?.replies?.length ?? 0;
  if (count <= 1) return null;
  const raw = user?.reply_index ?? count - 1;
  return { count, index: Math.max(0, Math.min(raw, count - 1)) };
}

/** Convert persisted server history into renderable chat messages. */
function historyToMessages(history: HistoryMessage[]): ChatMessage[] {
  const messages: ChatMessage[] = [];
  let currentUser: HistoryMessage | null = null;
  history.forEach((msg) => {
    if (msg.role === 'user') {
      currentUser = msg;
      messages.push({
        kind: 'user',
        id: uid(),
        text: msg.display || stripFileContents(msg.content),
        attachments: msg.attachments || [],
      });
    } else if (msg.role === 'assistant') {
      const versions = versionOf(currentUser);
      currentUser = null;
      messages.push({
        ...newAssistant(),
        done: true,
        attachments: msg.attachments || [],
        parts: splitAnswerParts(
          [{ type: 'answer' as const, id: uid(), text: msg.content || '' }],
          uid,
        ),
        ...(versions ? { versionCount: versions.count, versionIndex: versions.index } : {}),
      });
    } else if (msg.role === 'system') {
      const notice = parseCompactionNotice(msg.content || '');
      if (notice) {
        messages.push({
          kind: 'notice',
          id: uid(),
          title: t('context_compacted', 'Context compacted'),
          text: notice.text,
          meta: notice.count
            ? t('context_compacted_count', '{count} messages summarized').replace(
                '{count}',
                String(notice.count),
              )
            : '',
        });
      }
    }
  });
  return messages;
}

function reducer(state: AppState, action: Action): AppState {
  switch (action.type) {
    case 'SET_STATE': {
      const d = action.data;
      const pending = state.pendingWorkspaceId || d.default_workspace_id || null;
      return {
        ...state,
        workspaces: d.workspaces ?? state.workspaces,
        sessions: d.sessions ?? state.sessions,
        modes: d.modes ?? state.modes,
        defaultModeId: d.default_mode_id ?? state.defaultModeId,
        modelPresets: d.model_presets ?? state.modelPresets,
        activeModelId: d.active_model_id ?? state.activeModelId,
        defaultWorkspaceId: d.default_workspace_id ?? state.defaultWorkspaceId,
        pendingWorkspaceId: pending,
      };
    }
    case 'SET_SESSIONS':
      return { ...state, sessions: action.sessions };
    case 'SET_MODES': {
      const defaultModeId = action.defaultModeId
        ?? action.modes[0]?.id
        ?? state.defaultModeId;
      const ids = new Set(action.modes.map((m) => m.id));
      // A plugin mode can disappear while a session still references it.
      // Reflect the server-side fallback immediately instead of showing a
      // mode that is no longer in the list.
      const sessions = state.sessions.map((s) =>
        s.mode && !ids.has(s.mode) ? { ...s, mode: defaultModeId } : s,
      );
      return { ...state, modes: action.modes, defaultModeId, sessions };
    }
    case 'SET_MODEL_PRESETS': {
      const activeModelId = action.activeModelId
        ?? (action.presets.some((p) => p.id === state.activeModelId)
          ? state.activeModelId
          : action.presets[0]?.id || '');
      return { ...state, modelPresets: action.presets, activeModelId };
    }
    case 'SET_SESSION_MODEL':
      return {
        ...state,
        sessions: state.sessions.map((s) =>
          s.id === action.sessionId
            ? {
                ...s,
                model_id: action.modelId,
                effective_model: action.effectiveModel === undefined
                  ? s.effective_model
                  : action.effectiveModel,
              }
            : s),
      };
    case 'SET_SESSION_MODE': {
      if (!action.sessionId) return state;
      const sessions = state.sessions.map((s) =>
        s.id === action.sessionId ? { ...s, mode: action.mode } : s,
      );
      return { ...state, sessions };
    }
    case 'SET_SESSION_STREAM': {
      if (!action.sessionId) return state;
      let changed = false;
      const sessions = state.sessions.map((s) => {
        if (s.id !== action.sessionId || s.stream === action.enabled) return s;
        changed = true;
        return { ...s, stream: action.enabled };
      });
      return changed ? { ...state, sessions } : state;
    }
    case 'SET_SESSION_DIGEST': {
      if (!action.sessionId) return state;
      const sessions = state.sessions.map((s) =>
        s.id === action.sessionId ? { ...s, workspace_digest: action.enabled } : s,
      );
      return { ...state, sessions };
    }
    case 'SET_WORKSPACES':
      return { ...state, workspaces: action.workspaces };
    case 'SET_CURRENT':
      return {
        ...state,
        currentSessionId: action.sessionId,
        currentWorkspaceId: action.workspaceId,
        pendingWorkspaceId: action.workspaceId ?? state.pendingWorkspaceId,
      };
    case 'SET_PENDING_WORKSPACE':
      return { ...state, pendingWorkspaceId: action.workspaceId };
    case 'SET_CONNECTED':
      return { ...state, connected: action.value };
    case 'SET_PROCESSING': {
      const sid = resolveSessionId(state, action.sessionId);
      return withProcessing(state, sid, action.value);
    }
    case 'SET_SESSION_RUNNING': {
      // Authoritative busy flag pushed by the server for a specific session.
      // It keeps the sidebar badge honest for sessions this tab is not
      // watching, and doubles as a safety net that clears a stale
      // ``processing`` flag when a turn ends without us seeing the stream.
      const sid = action.sessionId;
      if (!sid) return state;
      const sessions = state.sessions.some((s) => s.id === sid && !!s.running !== action.running)
        ? state.sessions.map((s) => (s.id === sid ? { ...s, running: action.running } : s))
        : state.sessions;
      const processingBySession = !!state.processingBySession[sid] === action.running
        ? state.processingBySession
        : { ...state.processingBySession, [sid]: action.running };
      if (sessions === state.sessions && processingBySession === state.processingBySession) {
        return state;
      }
      return { ...state, sessions, processingBySession };
    }
    case 'SET_PANEL_OPEN':
      return { ...state, panelOpen: action.value };
    case 'SET_HOME':
      return { ...state, homeDir: action.path };
    case 'CLEAR_SESSION': {
      const sid = resolveSessionId(state, action.sessionId);
      if (!sid) return state;
      return withProcessing(withMessages(state, sid, []), sid, false);
    }
    case 'REMOVE_SESSION': {
      const sid = action.sessionId;
      if (!sid) return state;
      const { [sid]: _dropMessages, ...messagesBySession } = state.messagesBySession;
      const { [sid]: _dropProcessing, ...processingBySession } = state.processingBySession;
      const { [sid]: _dropQueue, ...queueBySession } = state.queueBySession;
      void _dropMessages;
      void _dropProcessing;
      void _dropQueue;
      return { ...state, messagesBySession, processingBySession, queueBySession };
    }
    case 'LOAD_HISTORY': {
      const sid = resolveSessionId(state, action.sessionId);
      return withMessages(state, sid, historyToMessages(action.history));
    }
    case 'COMPANION_MESSAGE': {
      const sid = resolveSessionId(state, action.sessionId);
      if (!sid) return state;
      if (action.history) return withMessages(state, sid, historyToMessages(action.history));
      if (!action.text) return state;
      const message: AssistantMessage = { ...newAssistant(), done: true,
        parts: splitAnswerParts(
          [{ type: 'answer' as const, id: uid(), text: action.text }],
          uid,
        ) };
      return withMessages(state, sid, [...messagesOf(state, sid), message]);
    }
    case 'SYNC_LIVE': {
      const sid = resolveSessionId(state, action.sessionId);
      if (!sid) return state;
      const messages = historyToMessages(action.history);
      const live = action.live;
      if (live.append_user && live.user) {
        messages.push({
          kind: 'user',
          id: uid(),
          text: live.user.text || '',
          attachments: live.user.attachments || [],
        });
      }
      const thinking = live.thinking || { active: false, done: false, elapsed_ms: 0, blocks: [] };
      messages.push({
        ...newAssistant(),
        restored: true,
        thinking: {
          active: !!thinking.active,
          done: !!thinking.done && !thinking.active,
          elapsedMs: thinking.elapsed_ms || 0,
          startedAt: thinking.active ? Date.now() : null,
          blocks: (thinking.blocks || []).map((block) => ({
            step: block.step,
            ...formatThinking(block.raw || ''),
          })),
        },
        parts: splitAnswerParts(
          (live.parts || []).map((part) => {
            const merged: MessagePart = { ...part, id: part.id || uid() };
            // The live snapshot speaks snake_case; lift the raw args buffer so
            // the restored card can keep showing its preview.
            if (merged.type === 'tool' && !merged.argsRaw && typeof part.args_raw === 'string') {
              merged.argsRaw = part.args_raw;
            }
            // Same for the live output of a command that is still running: a
            // tab opened mid-turn picks the feed up where it is.
            if (merged.type === 'tool' && !merged.liveOutput && typeof part.output_live === 'string') {
              merged.liveOutput = part.output_live;
            }
            return merged;
          }),
          uid,
        ),
      });
      return withProcessing(withMessages(state, sid, messages), sid, true);
    }
    case 'ADD_USER': {
      const sid = resolveSessionId(state, action.sessionId);
      if (!sid) return state;
      const messages = messagesOf(state, sid);
      return withMessages(state, sid, [
        ...messages,
        { kind: 'user', id: uid(), text: action.text, attachments: action.attachments },
      ]);
    }
    case 'ADD_ASSISTANT': {
      const sid = resolveSessionId(state, action.sessionId);
      if (!sid) return state;
      return withMessages(state, sid, [...messagesOf(state, sid), newAssistant()]);
    }
    case 'THINKING_START':
      return mutateSession(state, resolveSessionId(state, action.sessionId), (m) => ({
        ...m,
        thinking: { ...m.thinking, active: true, done: false, startedAt: Date.now() },
      }));
    case 'THINKING_BLOCK':
      return mutateSession(state, resolveSessionId(state, action.sessionId), (m) => {
        const blocks = m.thinking.blocks.slice();
        const existing = blocks.findIndex((b) => b.step === action.step);
        const formatted = formatThinking(action.summary || '');
        const block: ThinkingBlock = { step: action.step, ...formatted };
        if (existing >= 0) blocks[existing] = block;
        else blocks.push(block);
        return { ...m, thinking: { ...m.thinking, blocks } };
      });
    case 'THINKING_CHUNK':
      return mutateSession(state, resolveSessionId(state, action.sessionId), (m) => {
        const blocks = m.thinking.blocks.slice();
        let idx = blocks.findIndex((b) => b.step === action.step);
        if (idx < 0) {
          blocks.push({ step: action.step, title: '', content: '', raw: '' });
          idx = blocks.length - 1;
        }
        const formatted = formatThinking((blocks[idx].raw || '') + action.text);
        blocks[idx] = { step: action.step, ...formatted };
        return { ...m, thinking: { ...m.thinking, blocks } };
      });
    case 'THINKING_END':
      return mutateSession(state, resolveSessionId(state, action.sessionId), (m) => {
        const started = m.thinking.startedAt;
        const elapsed = started ? Date.now() - started : 0;
        return {
          ...m,
          thinking: {
            ...m.thinking,
            active: false,
            done: true,
            startedAt: null,
            elapsedMs: m.thinking.elapsedMs + elapsed,
          },
        };
      });
    case 'ANSWER_START':
      return mutateSession(state, resolveSessionId(state, action.sessionId), (m) => {
        const parts = m.parts.slice();
        const last = parts[parts.length - 1];
        if (!last || last.type !== 'answer' || last.text) {
          parts.push({ type: 'answer', id: uid(), text: '' });
        }
        return { ...m, parts };
      });
    case 'ANSWER_CHUNK':
      return mutateSession(state, resolveSessionId(state, action.sessionId), (m) => {
        const parts = m.parts.slice();
        const tail = parts[parts.length - 1];
        const base = tail && tail.type === 'answer' ? tail : null;
        const merged = {
          type: 'answer' as const,
          id: base?.id ?? uid(),
          text: (base?.text ?? '') + action.text,
        };
        if (base) parts[parts.length - 1] = merged;
        else parts.push(merged);
        // Only the new chunk plus a small overlap can contain a marker that has
        // not been consumed yet; scanning that window keeps streaming cheap.
        const from = Math.max(0, merged.text.length - action.text.length - 256);
        if (!containsReplyMarker(merged.text.slice(from))) {
          return { ...m, parts, restored: false };
        }
        // Split only the tail: earlier bubbles have already been finalized,
        // and keeping their ids stable stops the typewriter from restarting.
        parts.splice(parts.length - 1, 1, ...splitAnswerPart(merged, uid));
        return { ...m, parts, restored: false };
      });
    case 'TOOL_STREAMING': {
      return mutateSession(state, resolveSessionId(state, action.sessionId), (m) => {
        // The backend re-announces a tool call while its name is still
        // streaming in fragments; update that card in place rather than
        // appending a duplicate per fragment.
        const parts = m.parts.map((p) =>
          p.type === 'tool' && p.id === action.id && action.name ? { ...p, name: action.name } : p,
        );
        const known = m.parts.some((p) => p.type === 'tool' && p.id === action.id);
        if (!known) {
          parts.push({ type: 'tool', id: action.id, name: action.name, status: 'streaming' as const });
        }
        return { ...m, parts };
      });
    }
    case 'TOOL_READY': {
      // The model finished this call's arguments but the executor has not
      // reached it yet. Tools of one round run one after another, so a later
      // call can wait many seconds: without this state its card keeps claiming
      // "Receiving…" long after the JSON is complete.
      return mutateSession(state, resolveSessionId(state, action.sessionId), (m) => ({
        ...m,
        parts: m.parts.map((p) =>
          p.type === 'tool' && p.id === action.id
            ? {
                ...p,
                name: action.name || p.name,
                status:
                  p.status === 'running' || p.status === 'done'
                    ? p.status
                    : ('queued' as const),
              }
            : p,
        ),
      }));
    }
    case 'TOOL_ARGS': {
      return mutateSession(state, resolveSessionId(state, action.sessionId), (m) => ({
        ...m,
        parts: m.parts.map((p) =>
          p.type === 'tool' && p.id === action.id
            ? { ...p, argsRaw: (p.argsRaw || '') + action.text }
            : p,
        ),
      }));
    }
    case 'TOOL_OUTPUT': {
      // Output a running command already produced. An empty id means the
      // backend could not address the card, so it lands on the newest running
      // tool (tools run one at a time).
      return mutateSession(state, resolveSessionId(state, action.sessionId), (m) => {
        const target =
          action.id ||
          [...m.parts].reverse().find((p) => p.type === 'tool' && p.status === 'running')?.id ||
          '';
        if (!target) return m;
        return {
          ...m,
          parts: m.parts.map((p) =>
            p.type === 'tool' && p.id === target
              ? { ...p, liveOutput: (p.liveOutput || '') + action.text }
              : p,
          ),
        };
      });
    }
    case 'TOOL_EXEC': {
      const next = mutateSession(state, resolveSessionId(state, action.sessionId), (m) => {
        // Upgrade an existing streaming / queued placeholder if present.
        let upgraded = false;
        const parts = m.parts.map((p) => {
          if (p.type === 'tool' && p.id === action.id && (p.status === 'streaming' || p.status === 'queued')) {
            upgraded = true;
            return { ...p, name: action.name || p.name, args: action.args, argsRaw: undefined, status: 'running' as const };
          }
          return p;
        });
        if (!upgraded) {
          parts.push({ type: 'tool', id: action.id, name: action.name, args: action.args, status: 'running' });
        }
        return { ...m, parts };
      });
      // ``todo_write`` carries the whole list, so the panel can update the
      // instant the model revises its plan — before the tool even runs.
      if (action.name === 'todo_write') {
        return { ...next, todos: parseTodoArgs(action.args) };
      }
      return next;
    }
    case 'TOOL_RESULT':
      return mutateSession(state, resolveSessionId(state, action.sessionId), (m) => ({
        ...m,
        parts: m.parts.map((p) =>
          p.type === 'tool' && p.id === action.id
            ? {
                ...p,
                name: action.name || p.name,
                output: action.output,
                status: 'done' as const,
                // The final result carries the same text, framed properly.
                liveOutput: undefined,
              }
            : p,
        ),
      }));
    case 'ASK_START':
      return mutateSession(state, resolveSessionId(state, action.sessionId), (m) => ({
        ...m,
        parts: [...m.parts, { type: 'ask', ...action.ask }],
      }));
    case 'ASK_ANSWERED':
      return mutateSession(state, resolveSessionId(state, action.sessionId), (m) => ({
        ...m,
        parts: m.parts.map((p) =>
          p.type === 'ask' && p.id === action.id ? { ...p, answered: true, answer: action.answer } : p,
        ),
      }));
    case 'FINALIZE_MESSAGE': {
      // A non-streaming turn held the answer back, but thinking blocks and tool
      // cards were still shown live. Merge the finished answer into that same
      // assistant bubble instead of replacing the whole history, so those keep
      // their place.
      const sid = resolveSessionId(state, action.sessionId);
      if (!sid) return state;
      const messages = messagesOf(state, sid);
      let target = -1;
      for (let i = messages.length - 1; i >= 0; i -= 1) {
        if (messages[i].kind === 'assistant') {
          target = i;
          break;
        }
      }
      if (target < 0) return state;
      const current = messages[target] as AssistantMessage;
      // Drop any partial answer / sticker pieces (only possible when the user
      // flipped streaming off mid-turn); keep thinking, tools and questions.
      const kept = current.parts.filter((part) => part.type !== 'answer' && part.type !== 'sticker');
      const answer = splitAnswerParts(
        [{ type: 'answer' as const, id: uid(), text: action.content || '' }],
        uid,
      );
      const next = messages.slice();
      next[target] = {
        ...current,
        parts: [...kept, ...answer],
        attachments: action.attachments ?? current.attachments,
        done: true,
        interrupted: false,
      };
      return withMessages(state, sid, next);
    }
    case 'MESSAGE_COMPLETE': {
      const sid = resolveSessionId(state, action.sessionId);
      const next = mutateSession(state, sid, (m) => ({ ...m, done: true }));
      return withProcessing(next, sid, false);
    }
    case 'COMPACTION_NOTICE': {
      const sid = resolveSessionId(state, action.sessionId);
      if (!sid || !action.summary) return state;
      return withMessages(state, sid, [
        ...messagesOf(state, sid),
        {
          kind: 'notice',
          id: uid(),
          title: t('context_compacted', 'Context compacted'),
          text: action.summary,
          meta: t('context_compacted_meta', '{removed} old messages summarized · {remaining} kept')
            .replace('{removed}', String(action.removed))
            .replace('{remaining}', String(action.remaining)),
        },
      ]);
    }
    case 'SET_TODOS':
      return { ...state, todos: normalizeTodos(action.todos) };
    case 'RERUN_FROM_TURN': {
      // Drop the reply (and every later turn), optionally replacing the prompt,
      // then mount a fresh assistant bubble for the stream that follows.
      const sid = resolveSessionId(state, action.sessionId);
      if (!sid || action.turnIndex < 0) return state;
      const messages = messagesOf(state, sid).slice();
      let seen = 0;
      let target = -1;
      for (let i = 0; i < messages.length; i += 1) {
        if (messages[i].kind !== 'user') continue;
        if (seen === action.turnIndex) {
          target = i;
          break;
        }
        seen += 1;
      }
      if (target < 0) return state;
      if (action.text !== undefined) {
        const current = messages[target];
        if (current.kind === 'user') {
          messages[target] = { ...current, text: action.text };
        }
      }
      const next = messages.slice(0, target + 1);
      next.push(newAssistant());
      return withProcessing(withMessages(state, sid, next), sid, true);
    }
    case 'SET_VERSION_INFO': {
      const sid = resolveSessionId(state, action.sessionId);
      if (!sid) return state;
      const byIndex = new Map(action.versions.map((v) => [v.index, v]));
      let ordinal = -1;
      let changed = false;
      const messages = messagesOf(state, sid).map((msg) => {
        if (msg.kind !== 'assistant') return msg;
        ordinal += 1;
        const info = byIndex.get(ordinal);
        if (!info) return msg;
        const count = info.versions > 1 ? info.versions : undefined;
        if (msg.versionCount === count && msg.versionIndex === info.vindex) return msg;
        changed = true;
        return { ...msg, versionCount: count, versionIndex: info.vindex };
      });
      return changed ? withMessages(state, sid, messages) : state;
    }
    case 'SET_VERSION_TEXT': {
      const sid = resolveSessionId(state, action.sessionId);
      if (!sid) return state;
      let ordinal = -1;
      const messages = messagesOf(state, sid).map((msg) => {
        if (msg.kind !== 'assistant') return msg;
        ordinal += 1;
        if (ordinal !== action.assistantIndex) return msg;
        return {
          ...msg,
          parts: splitAnswerParts(
            [{ type: 'answer' as const, id: uid(), text: action.content }],
            uid,
          ),
          attachments: action.attachments,
          done: true,
          interrupted: false,
          versionCount: action.versionCount && action.versionCount > 1 ? action.versionCount : undefined,
          versionIndex: action.versionIndex ?? msg.versionIndex,
        };
      });
      return withMessages(state, sid, messages);
    }
    case 'REGENERATE_START': {
      const sid = resolveSessionId(state, action.sessionId);
      if (!sid) return state;
      const messages = messagesOf(state, sid).slice();
      while (messages.length && messages[messages.length - 1].kind === 'assistant') {
        messages.pop();
      }
      messages.push(newAssistant());
      return withProcessing(withMessages(state, sid, messages), sid, true);
    }
    case 'MESSAGE_INTERRUPTED': {
      const sid = resolveSessionId(state, action.sessionId);
      const next = mutateSession(state, sid, (m) => ({
        ...m,
        done: true,
        interrupted: action.resumable,
      }));
      return withProcessing(next, sid, false);
    }
    case 'CONTINUE_START': {
      const sid = resolveSessionId(state, action.sessionId);
      const next = mutateSession(state, sid, (m) => {
        const parts = m.parts.slice();
        // The last answer part holds the step that failed mid-stream. Drop it
        // so the resumed reply mounts a fresh bubble instead of appending to a
        // half-written one.
        const last = parts[parts.length - 1];
        if (last && last.type === 'answer') parts.pop();
        return { ...m, parts, interrupted: false, done: false };
      });
      return withProcessing(next, sid, true);
    }
    case 'SET_QUEUE': {
      const items = action.items || [];
      const queueBySession = items.length
        ? { ...state.queueBySession, [action.sessionId]: items }
        : (() => {
            const { [action.sessionId]: _drop, ...rest } = state.queueBySession;
            void _drop;
            return rest;
          })();
      const queueLimit = typeof action.max === 'number' && action.max > 0
        ? action.max
        : state.queueLimit;
      if (queueBySession === state.queueBySession && queueLimit === state.queueLimit) {
        return state;
      }
      return { ...state, queueBySession, queueLimit };
    }
    case 'SET_COMPOSER_DRAFT':
      return { ...state, composerDraft: action.value };
    default:
      return state;
  }
}

interface AppActions {
  switchToSession: (sessionId: string) => void;
  /**
   * Create a conversation. `inheritDigest` is tri-state: omitted = server
   * default (``web/config.json``), `true` = inherit the workspace background,
   * `false` = start clean.
   */
  createNewSession: (workspaceId?: string | null, inheritDigest?: boolean) => void;
  /** Toggle the workspace background (`<workspace_sessions>`) of a session. */
  setSessionDigest: (sessionId: string, enabled: boolean) => void;
  deleteSession: (sessionId: string) => void;
  clearCurrentHistory: () => void;
  renameSession: (sessionId: string, name: string) => void;
  createWorkspace: (path: string, activate?: boolean) => void;
  relocateWorkspace: (workspaceId: string, path: string) => void;
  renameWorkspace: (workspaceId: string, name: string) => void;
  deleteWorkspace: (workspaceId: string, deleteSessions: boolean) => void;
  sendTurn: (payload: {
    message: string;
    display: string;
    attachments: AttachmentRecord[];
    images: string[];
  }) => void;
  /** Park a prompt in the server-side queue while a turn is running. */
  queueTurn: (payload: {
    message: string;
    display: string;
    attachments: AttachmentRecord[];
    images: string[];
  }) => void;
  /** Drop one parked prompt before it is sent. */
  dequeueMessage: (id: string) => void;
  sendAskAnswer: (id: string, answer: string) => void;
  setMode: (modeId: string) => void;
  /** Switch the global main model / provider preset. */
  setModel: (modelId: string) => void;
  /** Turn token streaming on/off for the current conversation. */
  setStream: (enabled: boolean) => void;
  abortTurn: () => void;
  stopTurn: () => void;
  regenerate: () => void;
  /** Re-run one turn (assistant replies are kept as switchable versions). */
  regenerateTurn: (turnIndex: number) => void;
  /** Replace a prompt and regenerate the conversation from that turn. */
  editMessage: (turnIndex: number, text: string) => void;
  /** Show a stored version of an assistant reply. */
  selectVersion: (assistantIndex: number, versionIndex: number) => void;
  continueTurn: () => void;
  setComposerDraft: (value: string) => void;
  openPanel: () => void;
  closePanel: () => void;
  setHomeDir: (path: string) => void;
}

export type AppContextValue = AppState & {
  /** Messages of the currently selected session. */
  messages: ChatMessage[];
  /** Whether the currently selected session has a turn running. */
  processing: boolean;
  /** Whether the selected session streams the answer token by token. */
  streaming: boolean;
  /** Prompts waiting for the current turn to end, oldest first. */
  queuedMessages: QueuedMessage[];
} & AppActions;

const AppContext = createContext<AppContextValue | null>(null);

const EMPTY_MESSAGES: ChatMessage[] = [];
const EMPTY_QUEUE: QueuedMessage[] = [];

export function AppProvider({ children }: { children: ReactNode }) {
  const [state, dispatch] = useReducer(reducer, initialState);
  const stateRef = useRef(state);
  stateRef.current = state;

  const currentSessionRef = useRef<string | null>(null);
  currentSessionRef.current = state.currentSessionId;
  const processingRef = useRef(false);
  processingRef.current = !!(state.currentSessionId && state.processingBySession[state.currentSessionId]);

  const switchToSession = useCallback((sessionId: string) => {
    // Do not clear anything: each session keeps its own messages so an
    // in-flight turn keeps streaming into its session while we look elsewhere.
    dispatch({ type: 'SET_CURRENT', sessionId, workspaceId: null });
    try {
      localStorage.setItem(sessionStoreKey(), sessionId);
    } catch {
      /* ignore */
    }
    socket.emit('switch_session', { session_id: sessionId });
  }, []);

  const createNewSession = useCallback((workspaceId?: string | null, inheritDigest?: boolean) => {
    const wid = workspaceId || stateRef.current.pendingWorkspaceId || stateRef.current.defaultWorkspaceId;
    dispatch({ type: 'SET_PENDING_WORKSPACE', workspaceId: wid ?? null });
    const payload: Record<string, unknown> = {
      name: t('new_session', 'New Session'),
      workspace_id: wid,
    };
    // Only send the flag when the caller made a choice: the server then applies
    // the configured default (`session.inherit_workspace_digest`).
    if (typeof inheritDigest === 'boolean') payload.workspace_digest = inheritDigest;
    socket.emit('create_session', payload);
  }, []);

  const setSessionDigest = useCallback((sessionId: string, enabled: boolean) => {
    if (!sessionId) return;
    dispatch({ type: 'SET_SESSION_DIGEST', sessionId, enabled });
    socket.emit('set_session_digest', { session_id: sessionId, enabled });
  }, []);

  const deleteSession = useCallback((sessionId: string) => {
    socket.emit('delete_session', { session_id: sessionId });
    dispatch({ type: 'REMOVE_SESSION', sessionId });
    if (sessionId === currentSessionRef.current) {
      dispatch({ type: 'SET_CURRENT', sessionId: null, workspaceId: null });
      try {
        localStorage.removeItem(sessionStoreKey());
      } catch {
        /* ignore */
      }
    }
  }, []);

  const clearCurrentHistory = useCallback(() => {
    const sid = currentSessionRef.current;
    if (!sid) return;
    dispatch({ type: 'CLEAR_SESSION', sessionId: sid });
    socket.emit('clear_history', { session_id: sid });
  }, []);

  const renameSession = useCallback((sessionId: string, name: string) => {
    if (!name) return;
    socket.emit('rename_session', { session_id: sessionId, name });
  }, []);

  const createWorkspace = useCallback((path: string, activate = false) => {
    socket.emit('create_workspace', { path, activate });
  }, []);

  const relocateWorkspace = useCallback((workspaceId: string, path: string) => {
    socket.emit('relocate_workspace', { workspace_id: workspaceId, path });
  }, []);

  const renameWorkspace = useCallback((workspaceId: string, name: string) => {
    socket.emit('rename_workspace', { workspace_id: workspaceId, name });
  }, []);

  const deleteWorkspace = useCallback((workspaceId: string, deleteSessions: boolean) => {
    socket.emit('delete_workspace', { workspace_id: workspaceId, delete_sessions: deleteSessions });
  }, []);

  const sendTurn = useCallback(
    (payload: { message: string; display: string; attachments: AttachmentRecord[]; images: string[] }) => {
      const sid = currentSessionRef.current;
      if (!sid || processingRef.current) return;
      dispatch({ type: 'ADD_USER', text: payload.display, attachments: payload.attachments, sessionId: sid });
      dispatch({ type: 'ADD_ASSISTANT', sessionId: sid });
      dispatch({ type: 'SET_PROCESSING', value: true, sessionId: sid });
      socket.emit('send_message', {
        session_id: sid,
        message: payload.message,
        display: payload.display,
        attachments: payload.attachments,
        images: payload.images,
      });
    },
    [],
  );

  const queueTurn = useCallback(
    (payload: { message: string; display: string; attachments: AttachmentRecord[]; images: string[] }) => {
      const sid = currentSessionRef.current;
      if (!sid) return;
      // No bubbles are dispatched here: the server parks the prompt and emits
      // ``turn:started`` (without ``origin_sid``) the moment the running turn
      // ends, so every tab - this one included - renders it when it is really
      // sent, in the right order.
      socket.emit('send_message', {
        session_id: sid,
        message: payload.message,
        display: payload.display,
        attachments: payload.attachments,
        images: payload.images,
      });
    },
    [],
  );

  const dequeueMessage = useCallback((id: string) => {
    const sid = currentSessionRef.current;
    if (!sid || !id) return;
    socket.emit('dequeue_message', { session_id: sid, id });
  }, []);

  const sendAskAnswer = useCallback((id: string, answer: string) => {
    dispatch({ type: 'ASK_ANSWERED', id, answer, sessionId: currentSessionRef.current });
    socket.emit('ask_answer', { id, answer });
  }, []);

  const setMode = useCallback((modeId: string) => {
    const sid = currentSessionRef.current;
    if (!sid || !modeId) return;
    // Optimistic: the selector should react immediately; the server echoes
    // ``mode:changed`` to every tab (including this one) with the final value.
    dispatch({ type: 'SET_SESSION_MODE', sessionId: sid, mode: modeId });
    // Pure-chat modes start with streaming off. Mirror that immediately so the
    // toggle does not look enabled for one round-trip.
    const mode = stateRef.current.modes.find((item) => item.id === modeId);
    if (mode && mode.streaming === false) {
      dispatch({ type: 'SET_SESSION_STREAM', sessionId: sid, enabled: false });
    }
    socket.emit('set_mode', { session_id: sid, mode: modeId });
  }, []);

  const setModel = useCallback((modelId: string) => {
    const sid = currentSessionRef.current;
    if (!sid || !modelId) return;
    dispatch({ type: 'SET_SESSION_MODEL', sessionId: sid, modelId });
    socket.emit('set_model', { session_id: sid, model_id: modelId });
  }, []);

  const setStream = useCallback((enabled: boolean) => {
    const sid = currentSessionRef.current;
    if (!sid) return;
    dispatch({ type: 'SET_SESSION_STREAM', sessionId: sid, enabled });
    socket.emit('set_stream', { session_id: sid, enabled });
  }, []);

  const abortTurn = useCallback(() => {
    const sid = currentSessionRef.current;
    if (!sid) return;
    socket.emit('abort_message', { session_id: sid });
  }, []);

  const stopTurn = useCallback(() => {
    const sid = currentSessionRef.current;
    if (!sid) return;
    // ``/stop`` goes through the normal message channel (the server treats it
    // as a control action: it cancels the main-model stream, releases a blocked
    // ``ask_user`` and drops queued messages) but no bubbles are dispatched for
    // it -- sending it via ``sendTurn`` is impossible anyway, its processing
    // guard would swallow it.
    socket.emit('send_message', {
      session_id: sid,
      message: '/stop',
      display: '/stop',
      attachments: [],
      images: [],
    });
  }, []);

  /** Ordinal of the last user turn in the current session. */
  const lastTurnIndex = useCallback((): number => {
    const sid = currentSessionRef.current;
    const messages = sid ? stateRef.current.messagesBySession[sid] || [] : [];
    return messages.reduce((n, m) => (m.kind === 'user' ? n + 1 : n), -1);
  }, []);

  const regenerateTurn = useCallback((turnIndex: number) => {
    const sid = currentSessionRef.current;
    if (!sid || processingRef.current || turnIndex < 0) return;
    dispatch({ type: 'RERUN_FROM_TURN', sessionId: sid, turnIndex });
    socket.emit('regenerate', { session_id: sid, turn_index: turnIndex });
  }, []);

  const regenerate = useCallback(() => {
    const sid = currentSessionRef.current;
    if (!sid || processingRef.current) return;
    const turnIndex = lastTurnIndex();
    if (turnIndex < 0) return;
    dispatch({ type: 'RERUN_FROM_TURN', sessionId: sid, turnIndex });
    socket.emit('regenerate', { session_id: sid, turn_index: turnIndex });
  }, [lastTurnIndex]);

  const editMessage = useCallback((turnIndex: number, text: string) => {
    const sid = currentSessionRef.current;
    const value = text.trim();
    if (!sid || processingRef.current || !value || turnIndex < 0) return;
    dispatch({ type: 'RERUN_FROM_TURN', sessionId: sid, turnIndex, text: value });
    socket.emit('edit_message', { session_id: sid, turn_index: turnIndex, text: value });
  }, []);

  const selectVersion = useCallback((assistantIndex: number, versionIndex: number) => {
    const sid = currentSessionRef.current;
    if (!sid || processingRef.current) return;
    socket.emit('select_version', {
      session_id: sid,
      assistant_index: assistantIndex,
      version_index: versionIndex,
    });
  }, []);

  const continueTurn = useCallback(() => {
    const sid = currentSessionRef.current;
    if (!sid || processingRef.current) return;
    dispatch({ type: 'CONTINUE_START', sessionId: sid });
    socket.emit('continue_message', { session_id: sid });
  }, []);

  const setComposerDraft = useCallback((value: string) => {
    dispatch({ type: 'SET_COMPOSER_DRAFT', value });
  }, []);

  const openPanel = useCallback(() => dispatch({ type: 'SET_PANEL_OPEN', value: true }), []);
  const closePanel = useCallback(() => dispatch({ type: 'SET_PANEL_OPEN', value: false }), []);
  const setHomeDir = useCallback((path: string) => dispatch({ type: 'SET_HOME', path }), []);

  useEffect(() => {
    const onConnect = () => dispatch({ type: 'SET_CONNECTED', value: true });
    const onDisconnect = () => {
      dispatch({ type: 'SET_CONNECTED', value: false });
      // 计划内的重启 / 关闭会主动断开 socket，遮罩已经说明了原因，
      // 不要再叠一条“连接丢失”的错误提示。
      if (getServerControlState().phase === 'idle') {
        showToast(t('connection_lost', 'Connection lost. Reconnecting...'), 'error');
      }
    };
    const onStateInit = (data: StatePayload) => {
      dispatch({ type: 'SET_STATE', data });
      let last: string | null = null;
      try {
        last = localStorage.getItem(sessionStoreKey());
      } catch {
        last = null;
      }
      const known = last && (data.sessions || []).some((s) => s.id === last);
      if (known && last) switchToSession(last);
      else createNewSession(data.default_workspace_id);
    };
    const onStateUpdated = (data: StatePayload) => {
      dispatch({ type: 'SET_STATE', data });
      const sid = currentSessionRef.current;
      if (sid && data.sessions && !data.sessions.some((s) => s.id === sid)) {
        dispatch({ type: 'REMOVE_SESSION', sessionId: sid });
        dispatch({ type: 'SET_CURRENT', sessionId: null, workspaceId: null });
      }
    };
    const onWorkspacesUpdated = (data: { workspaces?: WorkspaceSummary[] }) => {
      if (Array.isArray(data.workspaces)) dispatch({ type: 'SET_WORKSPACES', workspaces: data.workspaces });
    };
    const onWorkspaceCreated = (data: { workspace?: WorkspaceSummary; activate?: boolean }) => {
      if (!data.workspace) return;
      dispatch({ type: 'SET_WORKSPACES', workspaces: [...stateRef.current.workspaces.filter((w) => w.id !== data.workspace!.id), data.workspace] });
      dispatch({ type: 'SET_PENDING_WORKSPACE', workspaceId: data.workspace.id });
      showToast(`${t('ws_added', 'Workspace added')}: ${data.workspace.name}`, 'success');
      if (data.activate) createNewSession(data.workspace.id);
    };
    const onWorkspaceError = (data: { message?: string }) => {
      showToast((data && data.message) || t('ws_error', 'Workspace operation failed'), 'error');
    };
    const onSessionCreated = (data: {
      session_id: string;
      workspace_id?: string | null;
      sessions?: SessionSummary[];
      workspaces?: WorkspaceSummary[];
      todos?: TodoItem[];
      processing?: boolean;
      mode?: string;
      stream?: boolean;
    }) => {
      // Only switch to the new (still empty) session — never wipe the session
      // the user was just in, or its running turn would look like it vanished.
      if (Array.isArray(data.sessions)) dispatch({ type: 'SET_SESSIONS', sessions: data.sessions });
      if (Array.isArray(data.workspaces)) dispatch({ type: 'SET_WORKSPACES', workspaces: data.workspaces });
      dispatch({ type: 'SET_CURRENT', sessionId: data.session_id, workspaceId: data.workspace_id ?? null });
      if (data.mode) {
        dispatch({ type: 'SET_SESSION_MODE', sessionId: data.session_id, mode: data.mode });
      }
      if (typeof data.stream === 'boolean') {
        dispatch({ type: 'SET_SESSION_STREAM', sessionId: data.session_id, enabled: data.stream });
      }
      if (data.processing) dispatch({ type: 'SET_PROCESSING', value: true, sessionId: data.session_id });
      if (Array.isArray(data.todos)) dispatch({ type: 'SET_TODOS', todos: data.todos });
      try {
        localStorage.setItem(sessionStoreKey(), data.session_id);
      } catch {
        /* ignore */
      }
    };
    const onSessionSwitched = (data: {
      session_id: string;
      workspace_id?: string | null;
      workspaces?: WorkspaceSummary[];
      sessions?: SessionSummary[];
      history?: HistoryMessage[];
      todos?: TodoItem[];
      processing?: boolean;
      live?: LiveTurnSnapshot | null;
      mode?: string;
      stream?: boolean;
      queue?: QueuedMessage[];
      queue_max?: number;
    }) => {
      if (Array.isArray(data.workspaces)) dispatch({ type: 'SET_WORKSPACES', workspaces: data.workspaces });
      if (Array.isArray(data.sessions)) dispatch({ type: 'SET_SESSIONS', sessions: data.sessions });
      const fallback = stateRef.current.sessions.find((s) => s.id === data.session_id);
      dispatch({
        type: 'SET_CURRENT',
        sessionId: data.session_id,
        workspaceId: data.workspace_id ?? fallback?.workspace_id ?? stateRef.current.defaultWorkspaceId,
      });
      if (data.mode) {
        dispatch({ type: 'SET_SESSION_MODE', sessionId: data.session_id, mode: data.mode });
      }
      if (typeof data.stream === 'boolean') {
        dispatch({ type: 'SET_SESSION_STREAM', sessionId: data.session_id, enabled: data.stream });
      }
      if (data.live) {
        // A turn is still running. Rebuild the pane from persisted history
        // plus the server's partial snapshot, so a refresh (or a tab that
        // missed the stream) shows the in-progress thinking/tool/answer.
        dispatch({
          type: 'SYNC_LIVE',
          sessionId: data.session_id,
          history: data.history || [],
          live: data.live,
        });
      } else {
        // Prefer the messages we already accumulated (they may include a turn
        // that just finished). Only replay server history when we have nothing
        // cached, or when the cached turn is stale because it completed while
        // this tab was disconnected and missed ``message:complete``.
        const cached = stateRef.current.messagesBySession[data.session_id];
        const cachedLast = cached && cached.length ? cached[cached.length - 1] : null;
        const staleStream = cachedLast?.kind === 'assistant' && !cachedLast.done
          && data.processing === false;
        if ((!cached || cached.length === 0 || staleStream) && data.history && data.history.length) {
          dispatch({ type: 'LOAD_HISTORY', sessionId: data.session_id, history: data.history });
        }
      }
      if (typeof data.processing === 'boolean') {
        dispatch({ type: 'SET_PROCESSING', value: data.processing, sessionId: data.session_id });
      }
      if (Array.isArray(data.queue)) {
        dispatch({
          type: 'SET_QUEUE',
          sessionId: data.session_id,
          items: data.queue,
          max: data.queue_max,
        });
      }
      if (Array.isArray(data.todos)) dispatch({ type: 'SET_TODOS', todos: data.todos });
    };
    const onTurnStarted = (data: {
      session_id?: string;
      origin_sid?: string;
      mode?: 'send' | 'regenerate' | 'continue' | 'edit';
      text?: string;
      attachments?: AttachmentRecord[];
      turn_index?: number;
    }) => {
      // The tab that sent the turn already seeded its own state.
      if (!data.session_id || data.origin_sid === socket.id) return;
      const msgs = stateRef.current.messagesBySession[data.session_id] || [];
      const last = msgs[msgs.length - 1];
      const prev = msgs[msgs.length - 2];
      const alreadyLive = last?.kind === 'assistant' && !last.done;
      if (data.mode === 'send') {
        // A concurrent ``session:switched`` may have restored the live turn
        // already; do not add the user + assistant pair twice.
        if (alreadyLive && prev?.kind === 'user' && prev.text === (data.text || '')) {
          dispatch({ type: 'SET_PROCESSING', value: true, sessionId: data.session_id });
          return;
        }
        dispatch({
          type: 'ADD_USER',
          sessionId: data.session_id,
          text: data.text || '',
          attachments: data.attachments || [],
        });
        dispatch({ type: 'ADD_ASSISTANT', sessionId: data.session_id });
        dispatch({ type: 'SET_PROCESSING', value: true, sessionId: data.session_id });
      } else if (data.mode === 'edit' || data.mode === 'regenerate') {
        // Another tab edited or regenerated a turn: drop everything from that
        // turn on, mirroring the origin tab's optimistic update.
        if (typeof data.turn_index === 'number') {
          if (!alreadyLive) {
            dispatch({
              type: 'RERUN_FROM_TURN',
              sessionId: data.session_id,
              turnIndex: data.turn_index,
              text: data.mode === 'edit' ? data.text || '' : undefined,
            });
          } else {
            dispatch({ type: 'SET_PROCESSING', value: true, sessionId: data.session_id });
          }
        } else if (data.mode === 'regenerate') {
          if (!alreadyLive) {
            dispatch({ type: 'REGENERATE_START', sessionId: data.session_id });
          } else {
            dispatch({ type: 'SET_PROCESSING', value: true, sessionId: data.session_id });
          }
        }
      } else if (data.mode === 'continue') {
        if (!alreadyLive) {
          dispatch({ type: 'CONTINUE_START', sessionId: data.session_id });
        } else {
          dispatch({ type: 'SET_PROCESSING', value: true, sessionId: data.session_id });
        }
      }
    };
    const onQueueUpdated = (data?: { session_id?: string; items?: QueuedMessage[]; max?: number }) => {
      if (!data || !data.session_id) return;
      dispatch({
        type: 'SET_QUEUE',
        sessionId: data.session_id,
        items: Array.isArray(data.items) ? data.items : [],
        max: data.max,
      });
    };
    const onSessionsUpdated = (data: { sessions?: SessionSummary[] }) => {
      if (Array.isArray(data.sessions)) dispatch({ type: 'SET_SESSIONS', sessions: data.sessions });
    };
    const onSessionDigest = (data: { session_id?: string; workspace_digest?: boolean }) => {
      if (!data?.session_id || typeof data.workspace_digest !== 'boolean') return;
      dispatch({
        type: 'SET_SESSION_DIGEST',
        sessionId: data.session_id,
        enabled: data.workspace_digest,
      });
    };
    const onModesUpdated = (data: { modes?: ModeInfo[]; default_mode_id?: string }) => {
      if (Array.isArray(data.modes)) {
        dispatch({
          type: 'SET_MODES',
          modes: data.modes,
          defaultModeId: data.default_mode_id,
        });
      }
    };
    const onModelsUpdated = (data: {
      model_presets?: ModelPresetSummary[];
      active_model_id?: string;
    }) => {
      if (Array.isArray(data?.model_presets)) {
        dispatch({
          type: 'SET_MODEL_PRESETS',
          presets: data.model_presets,
          activeModelId: data.active_model_id,
        });
      } else if (data?.active_model_id) {
        dispatch({
          type: 'SET_MODEL_PRESETS',
          presets: stateRef.current.modelPresets,
          activeModelId: data.active_model_id,
        });
      }
    };
    const onModelChanged = (data: {
      session_id?: string;
      model_id?: string;
      effective_model?: EffectiveModelSummary | null;
    }) => {
      if (!data?.session_id || !data.model_id) return;
      dispatch({
        type: 'SET_SESSION_MODEL',
        sessionId: data.session_id,
        modelId: data.model_id,
        effectiveModel: data.effective_model,
      });
    };
    const onModeChanged = (data: {
      session_id?: string;
      mode_id?: string;
      mode?: ModeInfo | null;
      stream?: boolean;
    }) => {
      const modeId = data?.mode_id || data?.mode?.id;
      if (data?.session_id && modeId) {
        dispatch({ type: 'SET_SESSION_MODE', sessionId: data.session_id, mode: modeId });
      }
      if (data?.session_id) {
        if (typeof data.stream === 'boolean') {
          dispatch({ type: 'SET_SESSION_STREAM', sessionId: data.session_id, enabled: data.stream });
        } else if (data.mode && data.mode.streaming === false) {
          // Older servers do not send ``stream``; the mode flag still says a
          // pure-chat mode must not stream.
          dispatch({ type: 'SET_SESSION_STREAM', sessionId: data.session_id, enabled: false });
        }
      }
    };
    const onStreamChanged = (data: { session_id?: string; stream?: boolean }) => {
      if (!data?.session_id || typeof data.stream !== 'boolean') return;
      dispatch({ type: 'SET_SESSION_STREAM', sessionId: data.session_id, enabled: data.stream });
    };
    const onSessionBusy = (data?: { session_id?: string; running?: boolean }) => {
      if (!data || !data.session_id) return;
      dispatch({
        type: 'SET_SESSION_RUNNING',
        sessionId: data.session_id,
        running: !!data.running,
      });
    };
    const onThinkingStart = (data?: { session_id?: string }) =>
      dispatch({ type: 'THINKING_START', sessionId: data?.session_id });
    const onThinkingBlock = (data: { step: number; summary: string; session_id?: string }) =>
      dispatch({ type: 'THINKING_BLOCK', step: data.step, summary: data.summary, sessionId: data.session_id });
    const onThinkingChunk = (data: { step: number; text: string; session_id?: string }) =>
      dispatch({ type: 'THINKING_CHUNK', step: data.step, text: data.text, sessionId: data.session_id });
    const onThinkingEnd = (data?: { session_id?: string }) =>
      dispatch({ type: 'THINKING_END', sessionId: data?.session_id });
    const onAnswerStart = (data?: { session_id?: string }) =>
      dispatch({ type: 'ANSWER_START', sessionId: data?.session_id });
    const onAnswerChunk = (data: { text: string; session_id?: string }) =>
      dispatch({ type: 'ANSWER_CHUNK', text: data.text, sessionId: data.session_id });
    const onToolStreaming = (data: { id: string; name: string; session_id?: string }) =>
      dispatch({ type: 'TOOL_STREAMING', id: data.id, name: data.name, sessionId: data.session_id });
    // Argument fragments can arrive dozens of times a second for a big payload
    // (a whole file body handed to ``write_file``). Re-rendering the preview
    // per fragment would tokenize the whole buffer each time, so deltas are
    // coalesced into ~16 updates a second — still live, far cheaper.
    const toolArgsBuffer = new Map<string, { text: string; session_id?: string }>();
    let toolArgsTimer: ReturnType<typeof setTimeout> | null = null;
    const flushToolArgs = () => {
      toolArgsTimer = null;
      toolArgsBuffer.forEach((entry, id) => {
        dispatch({ type: 'TOOL_ARGS', id, text: entry.text, sessionId: entry.session_id });
      });
      toolArgsBuffer.clear();
    };
    const onToolArgs = (data: { id: string; text?: string; session_id?: string }) => {
      const entry = toolArgsBuffer.get(data.id);
      if (entry) {
        entry.text += data.text || '';
        entry.session_id = data.session_id ?? entry.session_id;
      } else {
        toolArgsBuffer.set(data.id, { text: data.text || '', session_id: data.session_id });
      }
      if (toolArgsTimer === null) toolArgsTimer = setTimeout(flushToolArgs, 60);
    };
    // Arguments finished streaming; the call now waits for its turn in this
    // round. Flush any buffered fragments first so the settled preview is
    // complete, then flip the card from ``streaming`` to ``queued``.
    const onToolReady = (data: { id: string; name?: string; session_id?: string }) => {
      const entry = toolArgsBuffer.get(data.id);
      if (entry) {
        toolArgsBuffer.delete(data.id);
        dispatch({ type: 'TOOL_ARGS', id: data.id, text: entry.text, sessionId: entry.session_id ?? data.session_id });
      }
      dispatch({ type: 'TOOL_READY', id: data.id, name: data.name, sessionId: data.session_id });
    };
    const onToolExec = (data: { id: string; name: string; arguments?: unknown; session_id?: string }) => {
      // The parsed arguments supersede the preview; drop anything still
      // buffered so it cannot land on the now-running card.
      toolArgsBuffer.delete(data.id);
      dispatch({ type: 'TOOL_EXEC', id: data.id, name: data.name, args: data.arguments, sessionId: data.session_id });
    };
    // Live output of a long-running command. Same coalescing rule as the
    // argument fragments: a build log easily emits hundreds of chunks a
    // second, and each dispatch re-renders the card.
    const toolOutputBuffer = new Map<string, { text: string; session_id?: string }>();
    let toolOutputTimer: ReturnType<typeof setTimeout> | null = null;
    const flushToolOutput = () => {
      toolOutputTimer = null;
      toolOutputBuffer.forEach((entry, id) => {
        dispatch({ type: 'TOOL_OUTPUT', id, text: entry.text, sessionId: entry.session_id });
      });
      toolOutputBuffer.clear();
    };
    const onToolOutput = (data: { id?: string; text?: string; session_id?: string }) => {
      const key = data.id || '';
      const entry = toolOutputBuffer.get(key);
      if (entry) {
        entry.text += data.text || '';
        entry.session_id = data.session_id ?? entry.session_id;
      } else {
        toolOutputBuffer.set(key, { text: data.text || '', session_id: data.session_id });
      }
      if (toolOutputTimer === null) toolOutputTimer = setTimeout(flushToolOutput, 60);
    };
    const onToolResult = (data: { id: string; name?: string; output?: string; session_id?: string }) => {
      // Anything still buffered belongs to the run that just ended.
      toolOutputBuffer.delete(data.id);
      dispatch({ type: 'TOOL_RESULT', id: data.id, name: data.name, output: data.output ?? '', sessionId: data.session_id });
    };
    const onAskStart = (data: { id: string; question: string; options?: string[]; multi?: boolean; session_id?: string }) =>
      dispatch({
        type: 'ASK_START',
        sessionId: data.session_id,
        ask: {
          id: data.id,
          question: data.question || '',
          options: Array.isArray(data.options) ? data.options : [],
          multi: !!data.multi,
          answered: false,
          answer: '',
        },
      });
    const onMessageComplete = (data: {
      session_id?: string;
      todos?: TodoItem[];
      versions?: VersionInfo[];
      /** False = the server held the final answer back until the turn ended. */
      stream?: boolean;
      history?: HistoryMessage[];
    }) => {
      // A non-streaming turn sent no answer chunks. Merge the finished reply
      // into the live assistant bubble so its thinking blocks and tool cards
      // survive; only if this tab never mounted that bubble (e.g. it missed the
      // whole turn) fall back to the persisted history.
      if (data?.stream === false && Array.isArray(data.history)) {
        let content = '';
        let attachments: AttachmentRecord[] | undefined;
        for (let i = data.history.length - 1; i >= 0; i -= 1) {
          const entry = data.history[i];
          if (entry.role !== 'assistant') continue;
          content = entry.content || '';
          attachments = entry.attachments;
          break;
        }
        const sid = data.session_id;
        const messages = sid ? stateRef.current.messagesBySession[sid] || [] : [];
        const hasAssistant = messages.some((msg) => msg.kind === 'assistant');
        if (hasAssistant) {
          dispatch({
            type: 'FINALIZE_MESSAGE',
            sessionId: data.session_id,
            content,
            attachments,
          });
        } else {
          dispatch({ type: 'LOAD_HISTORY', sessionId: data.session_id, history: data.history });
        }
        dispatch({ type: 'MESSAGE_COMPLETE', sessionId: data.session_id });
      } else {
        dispatch({ type: 'MESSAGE_COMPLETE', sessionId: data?.session_id });
      }
      if (Array.isArray(data?.versions)) {
        dispatch({
          type: 'SET_VERSION_INFO',
          sessionId: data.session_id,
          versions: data.versions,
        });
      }
      if (Array.isArray(data?.todos)) dispatch({ type: 'SET_TODOS', todos: data.todos });
    };
    const onVersionChanged = (data: {
      session_id?: string;
      assistant_index?: number;
      version_index?: number;
      versions?: number;
      content?: string;
      attachments?: AttachmentRecord[];
    }) => {
      if (!data?.session_id || typeof data.assistant_index !== 'number') return;
      dispatch({
        type: 'SET_VERSION_TEXT',
        sessionId: data.session_id,
        assistantIndex: data.assistant_index,
        content: data.content || '',
        attachments: data.attachments || [],
        versionCount: data.versions,
        versionIndex: data.version_index,
      });
    };
    const onContextCompacted = (data: {
      session_id?: string;
      summary?: string;
      removed?: number;
      remaining?: number;
    }) => {
      if (!data?.summary) return;
      dispatch({
        type: 'COMPACTION_NOTICE',
        sessionId: data.session_id,
        summary: data.summary,
        removed: data.removed ?? 0,
        remaining: data.remaining ?? 0,
      });
    };
    const onTurnInterrupted = (data: { message?: string; resumable?: boolean; session_id?: string }) => {
      dispatch({ type: 'MESSAGE_INTERRUPTED', resumable: !!data.resumable, sessionId: data?.session_id });
      if (data.message) showToast(data.message, 'error');
    };
    const onError = (data: { message?: string; session_id?: string }) => {
      showToast(data.message || t('error_occurred', 'An error occurred'), 'error');
      dispatch({ type: 'SET_PROCESSING', value: false, sessionId: data?.session_id });
    };
    // Informational, non-fatal server message (e.g. the answer to ``/stop``).
    // Unlike ``error`` it must not touch the processing state: the stop is
    // applied by the running turn itself when it unwinds.
    const onNotice = (data: { message?: string; level?: string; session_id?: string }) => {
      if (!data?.message) return;
      showToast(data.message, data.level === 'error' ? 'error' : data.level === 'success' ? 'success' : 'info');
    };

    const onCompanionMessage = (data: { session_id?: string; text?: string; history?: HistoryMessage[]; sleeping?: boolean }) => {
      if (!data?.session_id) return;
      dispatch({ type: 'COMPANION_MESSAGE', sessionId: data.session_id,
        text: data.text || '', history: data.history, sleeping: data.sleeping });
      if (data.sleeping) showToast(t('waifu_web_sleeping', '陪伴模式正在睡觉，消息已保留，醒来后再回复。'), 'info');
    };

    socket.on('connect', onConnect);
    socket.on('disconnect', onDisconnect);
    socket.on('state:init', onStateInit);
    socket.on('state:updated', onStateUpdated);
    socket.on('workspaces:updated', onWorkspacesUpdated);
    socket.on('workspace:created', onWorkspaceCreated);
    socket.on('workspace:error', onWorkspaceError);
    socket.on('session:created', onSessionCreated);
    socket.on('session:switched', onSessionSwitched);
    socket.on('turn:started', onTurnStarted);
    socket.on('queue:updated', onQueueUpdated);
    socket.on('sessions:updated', onSessionsUpdated);
    socket.on('session:digest', onSessionDigest);
    socket.on('modes:updated', onModesUpdated);
    socket.on('models:updated', onModelsUpdated);
    socket.on('model:changed', onModelChanged);
    socket.on('mode:changed', onModeChanged);
    socket.on('stream:changed', onStreamChanged);
    socket.on('session:busy', onSessionBusy);
    socket.on('thinking:start', onThinkingStart);
    socket.on('thinking:block', onThinkingBlock);
    socket.on('thinking:summary_chunk', onThinkingChunk);
    socket.on('thinking:end', onThinkingEnd);
    socket.on('answer:start', onAnswerStart);
    socket.on('answer:chunk', onAnswerChunk);
    socket.on('tool:streaming', onToolStreaming);
    socket.on('tool:args', onToolArgs);
    socket.on('tool:ready', onToolReady);
    socket.on('tool:output', onToolOutput);
    socket.on('tool:exec', onToolExec);
    socket.on('tool:result', onToolResult);
    socket.on('ask:start', onAskStart);
    socket.on('message:complete', onMessageComplete);
    socket.on('companion:message', onCompanionMessage);
    socket.on('version:changed', onVersionChanged);
    socket.on('context:compacted', onContextCompacted);
    socket.on('turn:interrupted', onTurnInterrupted);
    socket.on('notice', onNotice);
    socket.on('error', onError);

    socket.connect();
    if (socket.connected) dispatch({ type: 'SET_CONNECTED', value: true });

    return () => {
      socket.off('connect', onConnect);
      socket.off('disconnect', onDisconnect);
      socket.off('state:init', onStateInit);
      socket.off('state:updated', onStateUpdated);
      socket.off('workspaces:updated', onWorkspacesUpdated);
      socket.off('workspace:created', onWorkspaceCreated);
      socket.off('workspace:error', onWorkspaceError);
      socket.off('session:created', onSessionCreated);
      socket.off('session:switched', onSessionSwitched);
      socket.off('turn:started', onTurnStarted);
      socket.off('queue:updated', onQueueUpdated);
      socket.off('sessions:updated', onSessionsUpdated);
      socket.off('session:digest', onSessionDigest);
      socket.off('modes:updated', onModesUpdated);
      socket.off('models:updated', onModelsUpdated);
      socket.off('model:changed', onModelChanged);
      socket.off('mode:changed', onModeChanged);
      socket.off('stream:changed', onStreamChanged);
      socket.off('session:busy', onSessionBusy);
      socket.off('thinking:start', onThinkingStart);
      socket.off('thinking:block', onThinkingBlock);
      socket.off('thinking:summary_chunk', onThinkingChunk);
      socket.off('thinking:end', onThinkingEnd);
      socket.off('answer:start', onAnswerStart);
      socket.off('answer:chunk', onAnswerChunk);
      socket.off('tool:streaming', onToolStreaming);
      socket.off('tool:args', onToolArgs);
      socket.off('tool:ready', onToolReady);
      if (toolArgsTimer !== null) clearTimeout(toolArgsTimer);
      socket.off('tool:output', onToolOutput);
      if (toolOutputTimer !== null) clearTimeout(toolOutputTimer);
      socket.off('tool:exec', onToolExec);
      socket.off('tool:result', onToolResult);
      socket.off('ask:start', onAskStart);
      socket.off('message:complete', onMessageComplete);
      socket.off('companion:message', onCompanionMessage);
      socket.off('version:changed', onVersionChanged);
      socket.off('context:compacted', onContextCompacted);
      socket.off('turn:interrupted', onTurnInterrupted);
      socket.off('notice', onNotice);
      socket.off('error', onError);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const messages = state.currentSessionId
    ? state.messagesBySession[state.currentSessionId] ?? EMPTY_MESSAGES
    : EMPTY_MESSAGES;
  const processing = state.currentSessionId
    ? !!state.processingBySession[state.currentSessionId]
    : false;
  const queuedMessages = state.currentSessionId
    ? state.queueBySession[state.currentSessionId] ?? EMPTY_QUEUE
    : EMPTY_QUEUE;
  const streaming = state.currentSessionId
    ? state.sessions.find((s) => s.id === state.currentSessionId)?.stream ?? true
    : true;

  const value = useMemo(
    () => ({
      ...state,
      messages,
      processing,
      queuedMessages,
      streaming,
      switchToSession,
      createNewSession,
      setSessionDigest,
      deleteSession,
      clearCurrentHistory,
      renameSession,
      createWorkspace,
      relocateWorkspace,
      renameWorkspace,
      deleteWorkspace,
      sendTurn,
      queueTurn,
      dequeueMessage,
      sendAskAnswer,
      setMode,
      setModel,
      setStream,
      abortTurn,
      stopTurn,
      regenerate,
      regenerateTurn,
      editMessage,
      selectVersion,
      continueTurn,
      setComposerDraft,
      openPanel,
      closePanel,
      setHomeDir,
    }),
    [
      state,
      messages,
      processing,
      queuedMessages,
      streaming,
      switchToSession,
      createNewSession,
      setSessionDigest,
      deleteSession,
      clearCurrentHistory,
      renameSession,
      createWorkspace,
      relocateWorkspace,
      renameWorkspace,
      deleteWorkspace,
      sendTurn,
      queueTurn,
      dequeueMessage,
      sendAskAnswer,
      setMode,
      setModel,
      setStream,
      abortTurn,
      stopTurn,
      regenerate,
      regenerateTurn,
      editMessage,
      selectVersion,
      continueTurn,
      setComposerDraft,
      openPanel,
      closePanel,
      setHomeDir,
    ],
  );

  return <AppContext.Provider value={value}>{children}</AppContext.Provider>;
}

export function useApp() {
  const ctx = useContext(AppContext);
  if (!ctx) throw new Error('useApp must be used within AppProvider');
  return ctx;
}
