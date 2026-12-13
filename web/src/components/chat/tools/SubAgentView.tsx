import { useState, type ReactNode } from 'react';
import { t } from '../../../lib/i18n';
import { Markdown } from '../Markdown';
import { isRecord, Pill, text, type ToolViewProps } from './shared';

const ROBOT_ICON = (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
    <rect x="4" y="8" width="16" height="12" rx="2" />
    <circle cx="9" cy="14" r="1" />
    <circle cx="15" cy="14" r="1" />
    <path d="M12 8V4" />
    <path d="M8 20v1.5M16 20v1.5" />
  </svg>
);

/** ``create_sub_agent`` / ``call_sub_agent`` (plugins/sub_agents). */
export function SubAgentView({ data, tool }: ToolViewProps): ReactNode {
  const [expanded, setExpanded] = useState(false);
  if (!isRecord(data)) return null;

  const args = isRecord(tool.args) ? tool.args : {};
  const agentId = text(data.agent_id) || text(args.agent_id);
  const name = text(data.name) || text(args.name);
  const model = text(data.model);
  const response = text(data.response);

  if (!agentId && !response && !name) return null;

  if (response) {
    const long = response.length > 900;
    const shown = expanded || !long ? response : `${response.slice(0, 900)}…`;
    return (
      <div className="flex flex-col gap-1.5">
        <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
          <span className="text-accent">{ROBOT_ICON}</span>
          <span className="min-w-0 truncate font-medium text-foreground/85">
            {name || agentId || t('tool_subagent_title', '子智能体')}
          </span>
          {agentId && <Pill>{agentId}</Pill>}
          {text(args.task) && (
            <span className="min-w-0 truncate" title={text(args.task)}>→ {text(args.task)}</span>
          )}
        </div>
        <div className="relative overflow-hidden rounded-lg border border-separator/60 bg-default/40 px-2.5 py-2">
          <div className="markdown-body text-xs">
            <Markdown text={shown} />
          </div>
          {!expanded && long && (
            <div className="pointer-events-none absolute inset-x-0 bottom-0 h-10 bg-gradient-to-t from-default to-transparent" />
          )}
        </div>
        {long && (
          <button
            type="button"
            onClick={() => setExpanded((value) => !value)}
            className="self-start rounded-lg px-1.5 py-0.5 text-[11px] font-medium text-accent transition hover:bg-accent/10"
          >
            {expanded ? t('tool_collapse', '收起') : t('web_expand_full', '展开全文')}
          </button>
        )}
      </div>
    );
  }

  return (
    <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
      <span className="text-accent">{ROBOT_ICON}</span>
      <span className="min-w-0 truncate font-medium text-foreground/90">
        {name || t('tool_subagent_created', '已创建子智能体')}
      </span>
      {model && <Pill tone="accent">{model}</Pill>}
      {agentId && <Pill>{agentId}</Pill>}
    </div>
  );
}
