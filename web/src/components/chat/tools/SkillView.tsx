import { useMemo, useState, type ReactNode } from 'react';
import { t } from '../../../lib/i18n';
import { Markdown } from '../Markdown';
import {
  isRecord,
  KeyValueGrid,
  numOf,
  Pill,
  recordsOf,
  text,
  ToolSection,
  type ToolViewProps,
} from './shared';

const BOOK_ICON = (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
    <path d="M4 19.5A2.5 2.5 0 016.5 17H20" />
    <path d="M6.5 2H20v20H6.5A2.5 2.5 0 014 19.5v-15A2.5 2.5 0 016.5 2z" />
  </svg>
);

function strList(value: unknown): string[] {
  return Array.isArray(value) ? value.map((item) => text(item)).filter(Boolean) : [];
}

function SkillRow({ skill, draft = false }: { skill: Record<string, unknown>; draft?: boolean }): ReactNode {
  const id = text(skill.id) || text(skill.name);
  const name = text(skill.name) || id;
  const description = text(skill.description);
  const source = text(skill.source);
  const enabled = skill.enabled !== false;
  const valid = skill.valid !== false;
  const tools = strList(skill.allowed_tools);

  return (
    <div className="flex flex-col gap-0.5 rounded-lg border border-separator/60 bg-default/50 px-2.5 py-1.5">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="text-accent">{BOOK_ICON}</span>
        <span className="min-w-0 truncate text-xs font-medium" title={id}>{name}</span>
        {name !== id && <span className="font-mono text-[10px] text-muted/70">{id}</span>}
        {draft ? (
          <Pill tone="warning">{t('tool_skill_draft', '草稿')}</Pill>
        ) : (
          source && <Pill tone={source === 'user' ? 'accent' : 'muted'}>{source}</Pill>
        )}
        {!enabled && <Pill tone="muted">{t('tool_skill_disabled', '已禁用')}</Pill>}
        {!valid && <Pill tone="danger">{t('tool_skill_invalid', '无效')}</Pill>}
        {tools.length > 0 && (
          <Pill>
            {t('tool_skill_tools', '{n} 个工具').replace('{n}', String(tools.length))}
          </Pill>
        )}
      </div>
      {description && (
        <div className="text-[11px] leading-[1.55] text-muted">{description}</div>
      )}
    </div>
  );
}

function SkillDetail({ data }: { data: Record<string, unknown> }): ReactNode {
  const [expanded, setExpanded] = useState(false);
  const name = text(data.name) || text(data.id) || t('tool_skill_title', '技能');
  const id = text(data.id);
  const description = text(data.description);
  const content = text(data.content);
  const tools = strList(data.allowed_tools);
  const resources = strList(data.resources);
  const long = content.length > 700;
  const shown = expanded || !long ? content : `${content.slice(0, 700)}…`;

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
        <span className="text-accent">{BOOK_ICON}</span>
        <span className="min-w-0 truncate font-medium text-foreground/90">{name}</span>
        {id && id !== name && <Pill>{id}</Pill>}
      </div>
      {description && <div className="text-[11px] leading-[1.6] text-muted">{description}</div>}
      {tools.length > 0 && (
        <div className="flex flex-wrap items-center gap-1">
          {tools.map((tool) => (
            <Pill key={tool} tone="accent">{tool}</Pill>
          ))}
        </div>
      )}
      {content && (
        <div className="relative overflow-hidden rounded-lg border border-separator/60 bg-default/40 px-2.5 py-2">
          <div className="markdown-body text-xs">
            <Markdown text={shown} />
          </div>
          {!expanded && long && (
            <div className="pointer-events-none absolute inset-x-0 bottom-0 h-10 bg-gradient-to-t from-default to-transparent" />
          )}
        </div>
      )}
      {long && (
        <button
          type="button"
          onClick={() => setExpanded((value) => !value)}
          className="self-start rounded-lg px-1.5 py-0.5 text-[11px] font-medium text-accent transition hover:bg-accent/10"
        >
          {expanded ? t('tool_collapse', '收起') : t('web_expand_full', '展开全文')}
        </button>
      )}
      {resources.length > 0 && (
        <ToolSection
          title={t('tool_skill_resources', '附属文件')}
          right={<span className="tabular-nums">{resources.length}</span>}
        >
          <div className="flex flex-col">
            {resources.slice(0, 12).map((resource) => (
              <span key={resource} className="truncate font-mono text-[11px] text-foreground/75" title={resource}>
                {resource}
              </span>
            ))}
            {resources.length > 12 && (
              <span className="mt-1 text-[10px] text-muted">
                {t('tool_more_items', '… 还有 {n} 项').replace('{n}', String(resources.length - 12))}
              </span>
            )}
          </div>
        </ToolSection>
      )}
    </div>
  );
}

export function SkillView({ data }: ToolViewProps): ReactNode {
  const skills = useMemo(() => (isRecord(data) ? recordsOf(data.skills) : []), [data]);
  const drafts = useMemo(() => (isRecord(data) ? recordsOf(data.drafts) : []), [data]);
  const installed = useMemo(() => (isRecord(data) ? recordsOf(data.installed) : []), [data]);

  if (!isRecord(data)) return null;

  if (skills.length > 0) {
    return (
      <div className="flex flex-col gap-1.5">
        <div className="flex items-center gap-1.5 text-[11px] text-muted">
          <span>{t('tool_skill_count', '{n} 个技能').replace('{n}', String(skills.length))}</span>
        </div>
        <div className="flex flex-col gap-1">
          {skills.map((skill, index) => (
            <SkillRow key={text(skill.id) || index} skill={skill} />
          ))}
        </div>
      </div>
    );
  }

  if (drafts.length > 0) {
    return (
      <div className="flex flex-col gap-1.5">
        <div className="flex items-center gap-1.5 text-[11px] text-muted">
          <span>{t('tool_skill_drafts', '{n} 个草稿').replace('{n}', String(drafts.length))}</span>
        </div>
        <div className="flex flex-col gap-1">
          {drafts.map((draft, index) => (
            <SkillRow key={text(draft.id) || index} skill={draft} draft />
          ))}
        </div>
      </div>
    );
  }

  if (installed.length > 0) {
    return (
      <div className="flex flex-col gap-1.5">
        <div className="flex items-center gap-1.5 text-[11px] text-muted">
          <Pill tone="success">
            {t('tool_skill_installed_count', '已安装 {n} 个').replace('{n}', String(installed.length))}
          </Pill>
        </div>
        <div className="flex flex-col gap-1">
          {installed.map((skill, index) => (
            <SkillRow
              key={text(skill.id) || index}
              skill={{ ...skill, enabled: skill.enabled !== false, valid: true }}
              draft={skill.draft === true}
            />
          ))}
        </div>
        {strList(data.warnings).length > 0 && (
          <div className="rounded-lg border border-warning/25 bg-warning/10 px-2.5 py-1.5 text-[11px] text-warning">
            {strList(data.warnings).join('\n')}
          </div>
        )}
      </div>
    );
  }

  // load_skill / manage_skill(show) return the whole handbook.
  if (text(data.content)) return <SkillDetail data={data} />;

  return (
    <KeyValueGrid
      items={[
        [t('tool_skill_id', '技能'), text(data.id)],
        [t('tool_skill_file', '文件'), text(data.file)],
        [t('tool_skill_enabled', '启用'), data.enabled == null ? '' : data.enabled ? 'on' : 'off'],
        [t('tool_skill_removed', '已移除'), numOf(data.removed) != null ? String(numOf(data.removed)) : ''],
        [t('tool_skill_archived', '归档位置'), text(data.archived)],
      ]}
    />
  );
}
