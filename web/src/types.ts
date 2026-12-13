export interface AttachmentRecord {
  id?: string;
  name: string;
  size?: number | null;
  mime?: string;
  url?: string;
  kind?: 'image' | 'file';
}

export interface WorkspaceSummary {
  id: string;
  name: string;
  path: string;
  created_at?: string;
  is_default: boolean;
  exists: boolean;
  session_count: number;
}

/** Actual model resolved for a conversation, including profile inheritance. */
export interface EffectiveModelSummary {
  selection_id: string;
  model: string;
  provider: string;
  base_url: string;
  supports_vision: boolean;
  source: 'config' | 'user' | 'profile' | 'follow_config';
  profile_id: string;
  profile_name: string;
}

export interface SessionSummary {
  id: string;
  name: string;
  created_at: string;
  updated_at: string;
  message_count: number;
  workspace_id: string | null;
  /** Execution mode selected for this conversation (Build / Plan / plugin). */
  mode?: string;
  /** Per-conversation model preset; defaults to follow_config. */
  model_id?: string;
  /** Actual model after follow_config resolves profile -> global config. */
  effective_model?: EffectiveModelSummary | null;
  /**
   * Whether the assistant reply is streamed token by token. Chat modes
   * (daily / companion) turn this off by default so the finished reply can be
   * segmented and decorated with stickers.
   */
  stream?: boolean;
  /** Server-side truth: a turn is in flight for this session right now. */
  running?: boolean;
  /**
   * Whether the system prompt may carry the workspace background
   * (`<workspace_sessions>` digests of sibling sessions). New sessions default
   * to `false`; toggle it from the chat header.
   */
  workspace_digest?: boolean;
}

/** A selectable execution mode (tool + plugin capability set). */
export interface ModeInfo {
  id: string;
  name: string;
  description: string;
  plugins: string[];
  excluded_plugins: string[];
  tools: string[] | null;
  prompt: string;
  aliases: string[];
  /** False for pure-chat modes: the browser starts with streaming off. */
  streaming?: boolean;
  source: 'builtin' | 'user' | 'plugin';
  builtin: boolean;
  editable: boolean;
}

/** One stored reply of a user turn (a regenerate creates a new version). */
export interface ReplyVersion {
  content: string;
  attachments?: AttachmentRecord[];
}

export interface HistoryMessage {
  role: 'user' | 'assistant' | 'system' | 'tool';
  content: string;
  display?: string;
  attachments?: AttachmentRecord[];
  /** Every reply generated for this user turn, oldest first. */
  replies?: ReplyVersion[];
  /** Index of the reply currently shown in ``replies``. */
  reply_index?: number;
}

/** Version metadata of one assistant reply; ``index`` is its assistant ordinal. */
export interface VersionInfo {
  index: number;
  versions: number;
  vindex: number;
}

export interface ThinkingBlock {
  step: number;
  title: string;
  content: string;
  raw: string;
}

export interface ThinkingState {
  active: boolean;
  done: boolean;
  elapsedMs: number;
  startedAt: number | null;
  blocks: ThinkingBlock[];
}

export interface ToolCall {
  id: string;
  name: string;
  args?: unknown;
  /** Raw argument JSON streamed so far (live preview while the call builds). */
  argsRaw?: string;
  output?: string;
  /** Output the running tool already produced (live feed, while ``running``). */
  liveOutput?: string;
  /**
   * ``streaming`` -- the model is still writing the arguments;
   * ``queued``    -- the arguments are complete, the call waits for its turn
   *                 (tools of one round run one after another);
   * ``running``   -- the executor is executing it;
   * ``done``      -- the result arrived.
   */
  status: ToolStatus;
}

export type ToolStatus = 'streaming' | 'queued' | 'running' | 'done';

export type TodoStatus = 'pending' | 'in_progress' | 'completed';
export type TodoPriority = 'high' | 'medium' | 'low';

export interface TodoItem {
  id: string;
  content: string;
  status: TodoStatus;
  priority: TodoPriority;
}

export interface AskCardData {
  id: string;
  question: string;
  options: string[];
  multi: boolean;
  answered: boolean;
  answer: string;
}

export interface AnswerSegment {
  id: string;
  text: string;
}

export type MessagePart =
  | { type: 'answer'; id: string; text: string }
  | { type: 'sticker'; id: string; query: string }
  | { type: 'tool'; id: string; name: string; args?: unknown; argsRaw?: string; output?: string; liveOutput?: string; status: ToolStatus }
  | ({ type: 'ask' } & AskCardData);

export interface AssistantMessage {
  kind: 'assistant';
  id: string;
  thinking: ThinkingState;
  parts: MessagePart[];
  /** Files this turn delivered (persisted on the history entry). */
  attachments?: AttachmentRecord[];
  done: boolean;
  interrupted?: boolean;
  /** Rebuilt from a live snapshot: render existing text without replaying it. */
  restored?: boolean;
  /** How many stored replies this turn has (only when > 1). */
  versionCount?: number;
  /** Index of the reply currently shown. */
  versionIndex?: number;
}

/** Partial state of a turn that is still running on the server. */
export interface LiveTurnThinkingBlock {
  step: number;
  raw: string;
}

export interface LiveTurnSnapshot {
  user: { text: string; attachments: AttachmentRecord[] } | null;
  append_user: boolean;
  started_at: number;
  thinking: {
    active: boolean;
    done: boolean;
    elapsed_ms: number;
    blocks: LiveTurnThinkingBlock[];
  };
  /** Tool parts may carry the snake-case raw args / live output buffers. */
  parts: (MessagePart & { args_raw?: string; output_live?: string })[];
}

export interface UserMessage {
  kind: 'user';
  id: string;
  text: string;
  attachments: AttachmentRecord[];
}

export interface NoticeMessage {
  kind: 'notice';
  id: string;
  title: string;
  text: string;
  meta?: string;
}

export type ChatMessage = UserMessage | AssistantMessage | NoticeMessage;

/** Browser-safe model preset shown by the composer model selector. */
export interface ModelPresetSummary {
  id: string;
  name: string;
  provider: string;
  model: string;
  supports_vision?: boolean;
  source?: 'config' | 'user' | 'profile' | 'follow_config';
  profile_id?: string;
  read_only?: boolean;
}

export interface StatePayload {
  workspaces?: WorkspaceSummary[];
  sessions?: SessionSummary[];
  default_workspace_id?: string;
  modes?: ModeInfo[];
  default_mode_id?: string;
  model_presets?: ModelPresetSummary[];
  active_model_id?: string;
}

export interface AvatarConfig {
  type: 'text' | 'image';
  value: string;
}

export interface WelcomeIcon {
  type: 'emoji' | 'image' | 'svg';
  value: string;
}

export interface StreamingLimits {
  /** Max chars rendered in the live-output panel (0 = unlimited). */
  live_output?: number;
  /** Max chars highlighted while a tool argument is still streaming (0 = unlimited). */
  arg_preview?: number;
  /** Max chars highlighted in a settled code block (0 = unlimited). */
  code_highlight?: number;
}

export interface WebConfig {
  avatar?: { ai?: AvatarConfig; user?: AvatarConfig };
  welcome?: { icon?: WelcomeIcon };
  streaming_limits?: StreamingLimits;
  [key: string]: unknown;
}

export interface GeneralSettings {
  web_username: string;
  thinking_summarize: boolean;
  queue_max: number;
  queue_batch: boolean;
}

/** Prompt typed while a turn is running, waiting for the turn to end. */
export interface QueuedMessage {
  id: string;
  text: string;
  attachments: AttachmentRecord[];
}

export interface ConfigFileInfo {
  name: string;
  path: string;
  format: string;
  size: number;
  modified: string;
}

export interface ConfigGroup {
  id: string;
  name: string;
  plugin: string | null;
  loaded: boolean;
  /** True when at least one file in the group declares a `config_ui:` block. */
  custom_ui?: boolean;
  files: ConfigFileInfo[];
}

export interface PluginState {
  name: string;
  description: string;
  enabled: boolean;
  locked?: boolean;
  /** ``local`` (this process) or ``remote`` (a plugin host). */
  origin?: 'local' | 'remote';
  remote_host?: string | null;
  available?: boolean;
}

export interface RemoteHostPlugin {
  name: string;
  remote_name: string;
  description: string;
  available: boolean;
  tools: number;
  commands: number;
  hooks: string[];
}

export interface RemoteHostState {
  id: string;
  host: string;
  port: number;
  enabled: boolean;
  state: string;
  detail: string;
  connected: boolean;
  latency_ms?: number | null;
  uptime?: number | null;
  last_error?: string;
  host_id?: string | null;
  namespace?: string;
  plugin_count?: number;
  tool_count?: number;
  command_count?: number;
  plugins?: RemoteHostPlugin[];
}

export interface MemoryItem {
  atom_id?: string;
  content: string;
  type?: string;
  importance?: number;
  tags?: string[];
  status?: string;
  scope?: string;
  persona?: string;
}

/* ------------------------------------------------------------------ admin */

export interface AdminModelInfo {
  configured: boolean;
  model: string;
  base_url: string;
  api_key: string;
  has_key: boolean;
  supports_vision: boolean;
  character_id: string;
  system_prompt: string;
  params: Record<string, unknown>;
  timeout: unknown;
  max_retries: number | null;
}

export interface AdminModels {
  main: AdminModelInfo;
  summary: AdminModelInfo;
  vision: AdminModelInfo;
}

/** One named model/provider preset selectable with `/model`. */
export interface AdminModelPreset {
  id: string;
  name: string;
  provider: string;
  model: string;
  base_url: string;
  api_key: string;
  has_key: boolean;
  params: Record<string, unknown>;
  supports_vision: boolean;
  timeout: unknown;
  max_retries: number | null;
  resume_interrupted_stream: boolean;
  source: 'config' | 'user' | 'profile' | 'follow_config';
  profile_id?: string;
  read_only?: boolean;
}

export interface AdminModelPresets {
  models: AdminModelPreset[];
  active_model_id: string;
}

export interface AdminStatCounters {
  requests: number;
  errors: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  /** 前缀缓存命中 / 未命中的 prompt token；都为 0 表示服务端未上报 */
  cache_hit_tokens: number;
  cache_miss_tokens: number;
  cache_tokens: number;
  /** 命中率 0~1；无缓存数据时为 null */
  cache_hit_rate: number | null;
  user_messages: number;
  assistant_messages: number;
  tool_calls: number;
  tool_errors: number;
}

export interface AdminStatSeriesPoint {
  ts: number;
  requests: number;
  errors: number;
  messages: number;
  prompt_tokens: number;
  completion_tokens: number;
  tokens: number;
  cache_hit_tokens: number;
  cache_miss_tokens: number;
  cache_hit_rate: number | null;
  tool_calls: number;
}

export interface AdminStats {
  success: boolean;
  range: string;
  seconds: number;
  granularity: 'hour' | 'day';
  window: AdminStatCounters;
  today: AdminStatCounters;
  totals: AdminStatCounters;
  series: AdminStatSeriesPoint[];
  models: {
    name: string;
    requests: number;
    errors: number;
    prompt_tokens: number;
    completion_tokens: number;
    tokens: number;
    cache_hit_tokens: number;
    cache_miss_tokens: number;
    cache_hit_rate: number | null;
  }[];
  roles: Record<string, { requests: number; errors: number }>;
  platforms: {
    name: string;
    user_messages: number;
    assistant_messages: number;
    messages: number;
  }[];
  tools: { name: string; calls: number; errors: number }[];
  oldest_day: string | null;
  system: {
    uptime: number;
    memory: { rss?: number; total?: number };
    started: number;
  };
}

export interface AdminOverview {
  success: boolean;
  app: {
    name: string;
    version: string;
    python: string;
    platform: string;
    project_root: string;
    config_path: string;
    language: string;
  };
  models: AdminModels;
  plugins: { total: number; enabled: number; disabled: number };
  sessions: { total: number; messages: number };
  workspaces: { total: number };
  memory: { enabled: boolean; total?: number; [key: string]: unknown };
  personas: { total: number; active: string | null };
}

export interface ConfigProfile {
  id: string;
  name: string;
  persona: { character_id: string; system_prompt: string } | null;
  bot_name?: string | null;
  plugins: string[];
  tools: string[] | null;
  main_model: Record<string, unknown> | null;
  planner: Record<string, unknown> | null;
  is_default?: boolean;
}

export interface ConfigProfileOptions {
  personas: Persona[];
  plugins: string[];
  tools: string[];
}

export interface Persona {
  id: string;
  name: string;
  character_id: string;
  system_prompt: string;
  description: string;
  created_at: string;
  updated_at: string;
}
