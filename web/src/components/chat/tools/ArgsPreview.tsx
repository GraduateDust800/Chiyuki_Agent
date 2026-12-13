import { useEffect, useMemo, useRef, type ComponentType, type ReactNode } from 'react';
import hljs from 'highlight.js';
import { t } from '../../../lib/i18n';
import { getStreamingLimit } from '../../../lib/config';
import type { ToolCall } from '../../../types';
import { partialFields, type PartialString } from '../../../lib/partialJson';
import { isRecord, langFromPath } from './shared';

/**
 * Live previews of a tool call's arguments while the model is still writing
 * them.
 *
 * This is a *separate axis* from the result renderers in ``./index``: a result
 * view matches on the parsed output, whereas a preview has to cope with a JSON
 * payload that is still half-written. Each preview therefore pulls the field it
 * cares about out of the partial stream (``partialFields``) and shows it in the
 * most readable form:
 *
 *   * shell / python / file writes -> highlighted code with a caret at the
 *     write head;
 *   * searches, prompts, questions -> plain text in the right wrapper;
 *   * everything else -> one "receiving..." line, never the raw JSON.
 */

export interface StreamPreviewProps {
  /** Raw argument JSON received so far — almost always incomplete. */
  raw: string;
  tool: ToolCall;
}

export interface StreamPreview {
  id: string;
  /** Tool names this preview claims (exact match). */
  names: string[];
  render: ComponentType<StreamPreviewProps>;
  /** One-liner for the collapsed card header while the call is still streaming. */
  summary?: (props: StreamPreviewProps) => string;
  /** True for the fallback that only says "receiving". */
  quiet?: boolean;
}

/** Fields for a preview: the live stream when there is one, else the settled args. */
function fieldsOf({ raw, tool }: StreamPreviewProps): Map<string, PartialString> {
  if (raw.trim()) return partialFields(raw);
  const out = new Map<string, PartialString>();
  if (isRecord(tool.args)) {
    for (const [name, value] of Object.entries(tool.args)) {
      if (typeof value === 'string') out.set(name, { value, done: true });
    }
  }
  return out;
}

function useFields(props: StreamPreviewProps): Map<string, PartialString> {
  const { raw, tool } = props;
  return useMemo(() => fieldsOf({ raw, tool }), [raw, tool]);
}

function firstOf(fields: Map<string, PartialString>, names: string[]): string {
  for (const name of names) {
    const hit = fields.get(name);
    if (hit) return hit.value;
  }
  return '';
}

/* -------------------------------------------------------------- rendering */

/**
 * Keep the preview cheap: huge payloads are shown head-first up to this size.
 * Configurable via ``streaming_limits.arg_preview`` (0 = unlimited).
 */
const MAX_CODE = getStreamingLimit('arg_preview', 6_000);

function escapeHtml(input: string): string {
  return input.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function highlighted(code: string, language: string): string {
  if (!code) return '';
  const limit = MAX_CODE;
  const src = limit > 0 && code.length > limit ? code.slice(0, limit) : code;
  try {
    if (language && hljs.getLanguage(language)) {
      // ``ignoreIllegals`` lets a half-written statement highlight anyway.
      return hljs.highlight(src, { language, ignoreIllegals: true }).value;
    }
  } catch {
    /* fall through to plain text */
  }
  return escapeHtml(src);
}

function charLabel(count: number): string {
  return t('tool_args_streaming_chars', '{n} chars').replace('{n}', String(count));
}

/** Blinking block cursor at the write head. Only shown while text is arriving. */
function Caret(): ReactNode {
  return <span className="stream-cursor text-accent">▌</span>;
}

function Frame({
  label,
  meta,
  live,
  children,
}: {
  label: string;
  meta?: string;
  live: boolean;
  children: ReactNode;
}): ReactNode {
  const scroller = useRef<HTMLDivElement | null>(null);
  // Stick to the bottom while streaming (the write head is there), but let the
  // user scroll back without being yanked down on the next fragment.
  const stick = useRef(true);
  const onScroll = () => {
    const el = scroller.current;
    if (el) stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
  };
  useEffect(() => {
    const el = scroller.current;
    if (el && live && stick.current) el.scrollTop = el.scrollHeight;
  });

  return (
    <div className="overflow-hidden rounded-lg border border-separator/50 bg-[#0f1319]">
      <div className="flex items-center justify-between gap-2 border-b border-white/5 px-2 py-1">
        <span className="flex min-w-0 items-center gap-1.5 font-mono text-[10px] uppercase tracking-wide text-white/40">
          <span className={`inline-block h-1.5 w-1.5 shrink-0 rounded-full bg-white/50 ${live ? 'animate-pulse' : ''}`} />
          <span className="truncate">{label}</span>
        </span>
        {meta && <span className="shrink-0 font-mono text-[10px] text-white/30">{meta}</span>}
      </div>
      <div ref={scroller} onScroll={onScroll} className="max-h-60 overflow-auto px-2.5 py-2">
        {children}
      </div>
    </div>
  );
}

/** One line of monospace text with a caret — used for paths, queries and URLs. */
function Line({
  value,
  prompt,
  tone = 'text-[#d7dde7]',
  caret = false,
  live,
}: {
  value: string;
  prompt?: string;
  tone?: string;
  caret?: boolean;
  live: boolean;
}): ReactNode {
  return (
    <div className="break-all font-mono text-[12px] leading-[1.55]">
      {prompt && <span className="select-none text-white/60">{prompt}</span>}
      <span className={value ? tone : 'text-white/30'}>
        {value || t('tool_stream_waiting', '等待参数…')}
      </span>
      {caret && live && <Caret />}
    </div>
  );
}

function LiveCode({
  code,
  language,
  prompt,
  caret = true,
  live,
}: {
  code: string;
  language: string;
  prompt?: string;
  caret?: boolean;
  live: boolean;
}): ReactNode {
  const html = useMemo(() => highlighted(code, language), [code, language]);
  const limit = MAX_CODE;
  const hidden = limit > 0 && code.length > limit ? code.length - limit : 0;
  return (
    <pre className="break-all whitespace-pre-wrap font-mono text-[12px] leading-[1.55] text-[#d7dde7]">
      {prompt && <span className="select-none text-white/60">{prompt}</span>}
      {code ? (
        // No ``.hljs`` class on purpose: the token classes are global in the
        // theme, while the base colour/background should stay ours.
        <code className="bg-transparent p-0" dangerouslySetInnerHTML={{ __html: html }} />
      ) : (
        <span className="text-white/30">{t('tool_stream_waiting', '等待参数…')}</span>
      )}
      {caret && live && <Caret />}
      {hidden > 0 && (
        <span className="text-white/25">
          {' '}
          {t('tool_stream_more', '还有 {n} 字符未预览').replace('{n}', String(hidden))}
        </span>
      )}
    </pre>
  );
}

/* ---------------------------------------------------------------- previews */

function isLive(tool: ToolCall): boolean {
  return tool.status === 'streaming';
}

function TerminalStream(props: StreamPreviewProps): ReactNode {
  const { tool } = props;
  const fields = useFields(props);
  const pip = tool.name === 'pip_install';
  const python = tool.name === 'execute_python_code';
  const code = firstOf(fields, [pip ? 'package_name' : python ? 'code' : 'command']);
  const language = python ? 'python' : pip ? '' : 'bash';
  const label = pip
    ? t('tool_stream_pip', '依赖安装')
    : python
      ? t('tool_stream_code', '代码')
      : t('tool_stream_command', '命令');
  return (
    <Frame
      label={label}
      meta={`${language || (pip ? 'pip' : 'text')} · ${charLabel(code.length)}`}
      live={isLive(tool)}
    >
      <LiveCode
        code={code}
        language={language}
        prompt={pip ? 'pip install ' : python ? '' : '$ '}
        live={isLive(tool)}
      />
    </Frame>
  );
}

function FileStream(props: StreamPreviewProps): ReactNode {
  const { tool } = props;
  const fields = useFields(props);
  const path = firstOf(fields, ['path']);
  const basePath = firstOf(fields, ['base']);
  const name = tool.name;
  const live = isLive(tool);

  let label = t('tool_stream_file', '文件');
  let code = '';
  let extra: ReactNode = null;
  let caretOnPath = false;

  if (name === 'write_file' || name === 'edit_file') {
    code = firstOf(fields, [name === 'write_file' ? 'content' : 'new_string']);
    label = name === 'write_file' ? t('tool_stream_writing', '正在写入') : t('tool_stream_editing', '正在编辑');
    extra = <LiveCode code={code} language={langFromPath(path)} live={live} />;
  } else if (name === 'grep') {
    label = t('tool_stream_searching', '正在搜索');
    extra = (
      <>
        <Line value={firstOf(fields, ['pattern'])} tone="text-[#e5c07b]" caret={!path} live={live} />
        {path && <Line value={path} prompt="› " tone="text-[#98c379]" caret live={live} />}
      </>
    );
  } else if (name === 'glob') {
    label = t('tool_stream_matching', '正在匹配');
    extra = (
      <>
        <Line value={firstOf(fields, ['pattern'])} tone="text-[#e5c07b]" caret={!basePath} live={live} />
        {basePath && <Line value={basePath} prompt="› " tone="text-[#98c379]" caret live={live} />}
      </>
    );
  } else if (name === 'list_files') {
    label = t('tool_stream_listing', '正在列出');
    extra = <Line value={path} prompt="› " tone="text-[#98c379]" caret live={live} />;
  } else {
    label = t('tool_stream_reading', '正在读取');
    caretOnPath = true;
  }

  const showPath = name === 'write_file' || name === 'edit_file' || name === 'read_file';
  return (
    <Frame label={label} meta={code ? charLabel(code.length) : undefined} live={live}>
      <div className="flex flex-col gap-1">
        {showPath && <Line value={path} prompt="› " tone="text-[#98c379]" caret={caretOnPath} live={live} />}
        {extra}
      </div>
    </Frame>
  );
}

/** A file path argument (send_file / view_image), marked like the file tools. */
function FilePathStream(props: StreamPreviewProps): ReactNode {
  const fields = useFields(props);
  const path = firstOf(fields, ['file', 'path']);
  const note = firstOf(fields, ['note']);
  const live = isLive(props.tool);
  return (
    <Frame label={t('tool_stream_file', '文件')} meta={charLabel(path.length)} live={live}>
      <div className="flex flex-col gap-1">
        <Line value={path} prompt="› " tone="text-[#98c379]" caret live={live} />
        {note && (
          <div className="break-words text-[12px] leading-[1.55] text-[#d7dde7]">
            {note}
            {live && <Caret />}
          </div>
        )}
      </div>
    </Frame>
  );
}

function SearchStream(props: StreamPreviewProps): ReactNode {
  const fields = useFields(props);
  const query = firstOf(fields, ['query', 'q']);
  const live = isLive(props.tool);
  return (
    <Frame label={t('tool_stream_searching', '正在搜索')} meta={charLabel(query.length)} live={live}>
      <div className="flex flex-col gap-2">
        <Line value={query} tone="text-[#61aeee]" caret live={live} />
        {/* Skeleton rows: results will land here, so reserve their shape. */}
        <div className="flex flex-col gap-1.5 pb-0.5">
          <div className="h-2 w-4/5 animate-pulse rounded bg-white/5" />
          <div className="h-2 w-3/5 animate-pulse rounded bg-white/5" />
        </div>
      </div>
    </Frame>
  );
}

function PageStream(props: StreamPreviewProps): ReactNode {
  const fields = useFields(props);
  const url = firstOf(fields, ['url']);
  const live = isLive(props.tool);
  return (
    <Frame label={t('tool_stream_page', '网页')} meta={charLabel(url.length)} live={live}>
      <Line value={url} prompt="→ " tone="text-[#61aeee]" caret live={live} />
    </Frame>
  );
}

function ImageGenStream(props: StreamPreviewProps): ReactNode {
  const fields = useFields(props);
  const prompt = firstOf(fields, ['prompt', 'query']);
  const live = isLive(props.tool);
  return (
    <Frame label={t('tool_stream_image', '生成图片')} meta={charLabel(prompt.length)} live={live}>
      <div className="flex flex-col gap-2">
        <div className="break-words text-[12px] leading-[1.55] text-[#d7dde7]">
          {prompt || <span className="text-white/30">{t('tool_stream_waiting', '等待参数…')}</span>}
          {live && <Caret />}
        </div>
        {/* A placeholder canvas that shimmers while the model composes. */}
        <div className="progress-live h-20 w-full rounded-md bg-gradient-to-br from-accent/25 via-accent/15 to-success/10" />
      </div>
    </Frame>
  );
}

function TodoStream(props: StreamPreviewProps): ReactNode {
  const { tool } = props;
  // ``todos`` is an array, so count the items that already streamed in rather
  // than trying to parse a half-written list.
  const count = useMemo(() => (props.raw.match(/"content"\s*:/g) || []).length, [props.raw]);
  const live = isLive(tool);
  return (
    <Frame label={t('tool_stream_todo', '待办')} live={live}>
      <div className="flex flex-col gap-1.5">
        <div className="text-[12px] text-[#d7dde7]">
          {t('tool_stream_todo_count', '已收到 {n} 条').replace('{n}', String(count))}
          {live && <Caret />}
        </div>
        {Array.from({ length: Math.min(count, 4) }, (_, index) => (
          <div key={index} className="h-2 animate-pulse rounded bg-white/5" />
        ))}
      </div>
    </Frame>
  );
}

function textPreview(key: string, fallback: string, fields: string[]): ComponentType<StreamPreviewProps> {
  return function TextStream(props: StreamPreviewProps): ReactNode {
    const values = useFields(props);
    const value = firstOf(values, fields);
    const live = isLive(props.tool);
    return (
      <Frame label={t(key, fallback)} meta={charLabel(value.length)} live={live}>
        <div className="break-words text-[12px] leading-[1.55] text-[#d7dde7]">
          {value || <span className="text-white/30">{t('tool_stream_waiting', '等待参数…')}</span>}
          {live && <Caret />}
        </div>
      </Frame>
    );
  };
}

function QuietStream({ raw, tool }: StreamPreviewProps): ReactNode {
  // A queued call already has its complete arguments; saying "receiving" there
  // would be wrong (and it is exactly what this preview is used for most).
  const queued = tool.status === 'queued';
  return (
    <div className="flex items-center gap-2 rounded-lg border border-separator/40 bg-default/40 px-2.5 py-1.5 text-xs text-accent">
      <span className={`inline-block h-1.5 w-1.5 shrink-0 rounded-full bg-accent ${queued ? '' : 'animate-pulse'}`} />
      <span className="min-w-0 flex-1 truncate">
        {queued
          ? t('tool_queued_body', 'Parameters ready, waiting to run…')
          : t('tool_streaming_body', '正在接收参数…')}
      </span>
      {raw.length > 0 && <span className="shrink-0 font-mono text-[10px] text-muted">{charLabel(raw.length)}</span>}
    </div>
  );
}

/* ---------------------------------------------------------------- registry */

const PREVIEWS: StreamPreview[] = [
  {
    id: 'terminal',
    names: ['execute_shell', 'execute_python_code', 'pip_install'],
    render: TerminalStream,
    summary: (p) => firstOf(fieldsOf(p), ['command', 'code', 'package_name']).split('\n')[0].slice(0, 60),
  },
  {
    id: 'file',
    names: ['read_file', 'write_file', 'edit_file', 'list_files', 'glob', 'grep'],
    render: FileStream,
    summary: (p) => {
      const fields = fieldsOf(p);
      const path = firstOf(fields, ['path']);
      if (path) return path.split(/[\\/]/).slice(-2).join('/');
      return firstOf(fields, ['pattern']);
    },
  },
  {
    id: 'search',
    names: ['web_search', 'Exa_Search_web_search_exa', 'search_web_images'],
    render: SearchStream,
    summary: (p) => firstOf(fieldsOf(p), ['query', 'q']).slice(0, 60),
  },
  {
    id: 'page',
    names: ['fetch_webpage', 'Exa_Search_web_fetch_exa'],
    render: PageStream,
    summary: (p) => firstOf(fieldsOf(p), ['url']).slice(0, 60),
  },
  {
    id: 'image_gen',
    names: ['generate_image'],
    render: ImageGenStream,
    summary: (p) => firstOf(fieldsOf(p), ['prompt', 'query']).replace(/\s+/g, ' ').slice(0, 60),
  },
  {
    id: 'todo',
    names: ['todo_write'],
    render: TodoStream,
  },
  {
    id: 'memory',
    names: ['store_memory', 'add_persistent_memory', 'kb_add'],
    render: textPreview('tool_stream_memory', '记忆', ['content']),
    summary: (p) => firstOf(fieldsOf(p), ['content']).replace(/\s+/g, ' ').slice(0, 60),
  },
  {
    id: 'memory_query',
    names: ['search_memories', 'kb_search', 'kb_find', 'learning_search'],
    render: textPreview('tool_stream_memory', '记忆', ['query']),
    summary: (p) => firstOf(fieldsOf(p), ['query']).slice(0, 60),
  },
  {
    id: 'skill',
    names: ['load_skill', 'install_skill', 'uninstall_skill'],
    render: textPreview('tool_stream_skill', '技能', ['name', 'id']),
    summary: (p) => firstOf(fieldsOf(p), ['name', 'id']),
  },
  {
    id: 'ask',
    names: ['ask_user'],
    render: textPreview('tool_stream_question', '问题', ['question']),
    summary: (p) => firstOf(fieldsOf(p), ['question']).replace(/\s+/g, ' ').slice(0, 60),
  },
  {
    id: 'send_file',
    names: ['send_file'],
    render: FilePathStream,
    summary: (p) => firstOf(fieldsOf(p), ['file', 'path']).split(/[\\/]/).pop() || '',
  },
  {
    id: 'sub_agent',
    names: ['create_sub_agent', 'call_sub_agent'],
    render: textPreview('tool_stream_subagent', '子智能体', ['task', 'prompt', 'message', 'name']),
    summary: (p) => firstOf(fieldsOf(p), ['task', 'prompt', 'message', 'name']).replace(/\s+/g, ' ').slice(0, 60),
  },
  {
    id: 'view_image',
    names: ['view_image'],
    render: FilePathStream,
    summary: (p) => firstOf(fieldsOf(p), ['path']).split(/[\\/]/).pop() || '',
  },
];

const QUIET: StreamPreview = {
  id: 'quiet',
  names: [],
  render: QuietStream,
  quiet: true,
};

/** Preview for a tool name; unknown tools get the quiet fallback. */
export function previewFor(name: string): StreamPreview {
  return PREVIEWS.find((preview) => preview.names.includes(name)) || QUIET;
}

/** True when the preview would only say "receiving" and nothing else. */
export function isQuietPreview(preview: StreamPreview): boolean {
  return !!preview.quiet;
}
