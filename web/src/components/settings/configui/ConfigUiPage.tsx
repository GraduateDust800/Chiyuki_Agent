import { t } from '../../../lib/i18n';
import {
  useEffect,
  useId,
  useMemo,
  useState,
  type CSSProperties,
  type ReactNode,
} from 'react';
import { ConfigForm } from '../ConfigForm';
import { ConfigUiFieldView, widthClass } from './ConfigUiField';
import type { ConfigUiSchema, ConfigUiSection } from './types';
import {
  evalCondition,
  normalizeSections,
  overlayData,
  parsePath,
  scopeCss,
  setAt,
  undeclaredData,
  type Path,
} from './schema';

function baseCss(scope: string): string {
  return `
${scope}{--cu-accent:var(--accent);--cu-accent-fg:var(--accent-foreground);--cu-radius:var(--radius);--cu-surface:var(--surface);--cu-border:var(--border);--cu-text:var(--foreground);--cu-muted:var(--muted);--cu-font:inherit;color:var(--cu-text);font-family:var(--cu-font);}
${scope} .cu-card{background:var(--cu-surface);border:1px solid var(--cu-border);border-radius:calc(var(--cu-radius) * 1.5);}
${scope} .cu-badge{background:color-mix(in oklab, var(--cu-accent) 16%, transparent);color:var(--cu-accent);}
${scope} .cu-tab{border-radius:var(--cu-radius);color:var(--cu-muted);transition:background .15s,color .15s;}
${scope} .cu-tab[data-active="true"]{background:color-mix(in oklab, var(--cu-accent) 16%, transparent);color:var(--cu-accent);}
${scope} .cu-tab:hover{color:var(--cu-text);}
${scope} :is(input,textarea,select):focus{border-color:var(--cu-accent);box-shadow:0 0 0 3px color-mix(in oklab, var(--cu-accent) 18%, transparent);outline:none;}
${scope} input[type="range"]{accent-color:var(--cu-accent);}
${scope} .cu-section-title{font-size:13px;font-weight:600;color:var(--cu-text);}
`;
}

function Icon({ value }: { value?: string }): ReactNode {
  if (!value) return null;
  if (/^(https?:|data:image)/i.test(value)) {
    return <img src={value} alt="" className="h-9 w-9 shrink-0 rounded-xl object-cover" />;
  }
  return <span className="shrink-0 text-2xl leading-none">{value}</span>;
}

function SectionCard({
  section,
  index,
  data,
  disabled,
  onChange,
}: {
  section: ConfigUiSection;
  index: number;
  data: unknown;
  disabled: boolean;
  onChange: (path: Path, value: unknown) => void;
}): ReactNode {
  const [open, setOpen] = useState(!section.collapsed);
  const columns = section.columns || 2;
  const gridCls = columns === 1 ? 'md:grid-cols-3' : columns === 3 ? 'md:grid-cols-6' : 'md:grid-cols-6';
  const collapsed = !!section.collapsed;

  return (
    <section className="cu-card p-4" data-cu-section={section.id || index}>
      {(section.title || section.description) && (
        <header className="mb-3 flex items-start gap-2">
          <Icon value={section.icon} />
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              {section.title && <h3 className="cu-section-title">{section.title}</h3>}
              {collapsed && (
                <button
                  type="button"
                  className="ml-auto text-[11px] text-[var(--cu-muted)] transition hover:text-foreground"
                  onClick={() => setOpen((prev) => !prev)}
                >
                  {open ? t('config_ui_collapse', '收起') : t('config_ui_expand', '展开')}
                </button>
              )}
            </div>
            {section.description && (
              <p className="mt-0.5 text-[11px] leading-relaxed text-[var(--cu-muted)]">
                {section.description}
              </p>
            )}
          </div>
        </header>
      )}

      {open && (
        <div className={`grid grid-cols-1 gap-x-4 gap-y-3.5 ${gridCls}`}>
          {section.fields
            .filter((field) => evalCondition(field.visible_if, data))
            .map((field) => (
              <ConfigUiFieldView
                key={field.key}
                field={field}
                data={data}
                path={parsePath(field.key)}
                disabled={disabled || (!!field.disabled_if && evalCondition(field.disabled_if, data))}
                onChange={onChange}
                className={widthClass(field)}
              />
            ))}
        </div>
      )}
    </section>
  );
}

export function ConfigUiPage({
  schema,
  data,
  hints,
  title,
  onChange,
}: {
  schema: ConfigUiSchema;
  data: unknown;
  hints?: Record<string, string>;
  title?: string;
  onChange: (data: unknown) => void;
}): ReactNode {
  const rawId = useId();
  const scopeId = `cu-${rawId.replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const scope = `[data-cu-root="${scopeId}"]`;

  const sections = useMemo(() => normalizeSections(schema, data), [schema, data]);
  const [tab, setTab] = useState(0);

  useEffect(() => {
    setTab(0);
  }, [schema]);

  const handleChange = (path: Path, value: unknown) => {
    onChange(setAt(data, path, value));
  };

  const topFields = useMemo(() => sections.flatMap((section) => section.fields), [sections]);
  const extras = useMemo(
    () => (schema.show_extra === false ? null : undeclaredData(data, topFields)),
    [schema.show_extra, data, topFields],
  );

  const theme = schema.theme || {};
  const style: CSSProperties = { maxWidth: theme.max_width };
  const vars = style as unknown as Record<string, string | undefined>;
  if (theme.accent) vars['--cu-accent'] = theme.accent;
  if (theme.accent_fg) vars['--cu-accent-fg'] = theme.accent_fg;
  if (theme.radius) vars['--cu-radius'] = theme.radius;
  if (theme.font) vars['--cu-font'] = theme.font;
  if (theme.surface) vars['--cu-surface'] = theme.surface;
  if (theme.border) vars['--cu-border'] = theme.border;
  if (theme.text) vars['--cu-text'] = theme.text;
  if (theme.muted) vars['--cu-muted'] = theme.muted;
  if (theme.gap) vars['--cu-gap'] = theme.gap;

  const css = useMemo(
    () => baseCss(scope) + (schema.css ? '\n' + scopeCss(schema.css, scope) : ''),
    [schema.css, scope],
  );

  const layout = schema.layout || 'sections';
  const current = sections[Math.min(tab, sections.length - 1)];

  return (
    <div
      data-cu-root={scopeId}
      className="mx-auto flex w-full flex-col"
      style={{ ...style, background: theme.background }}
    >
      <style>{css}</style>

      {(schema.title || schema.subtitle || schema.icon) && (
        <header className="mb-4 flex items-start gap-3">
          <Icon value={schema.icon} />
          <div className="min-w-0">
            <h2 className="text-base font-semibold text-[var(--cu-text)]">
              {schema.title || title}
            </h2>
            {schema.subtitle && (
              <p className="mt-0.5 text-xs leading-relaxed text-[var(--cu-muted)]">
                {schema.subtitle}
              </p>
            )}
          </div>
        </header>
      )}

      {!!schema._errors?.length && (
        <div
          className="mb-3 rounded-[var(--cu-radius)] border px-3 py-2 text-[11px] leading-relaxed"
          style={{ borderColor: 'var(--cu-border)', background: 'var(--cu-surface)', color: 'var(--warning)' }}
        >
          {schema._errors.map((error, index) => (
            <div key={index}>{error}</div>
          ))}
        </div>
      )}

      {layout === 'tabs' && sections.length > 1 && (
        <div className="mb-3 flex flex-wrap gap-1 rounded-[var(--cu-radius)] border border-[var(--cu-border)] p-1">
          {sections.map((section, index) => (
            <button
              key={section.id || index}
              type="button"
              className="cu-tab px-3 py-1.5 text-xs font-medium"
              data-active={index === tab}
              onClick={() => setTab(index)}
            >
              {section.icon ? `${section.icon} ` : ''}
              {section.title ||
                t('config_ui_group_n', '第 {n} 组').replace('{n}', String(index + 1))}
            </button>
          ))}
        </div>
      )}

      <div className="flex flex-col" style={{ gap: 'var(--cu-gap, 12px)' }}>
        {sections.length === 0 && (
          <div className="rounded-[var(--cu-radius)] border border-dashed border-[var(--cu-border)] p-4 text-xs text-[var(--cu-muted)]">
            {t('config_ui_empty', 'config_ui 里没有可渲染的字段喵～')}
          </div>
        )}

        {layout === 'tabs' && current ? (
          <SectionCard
            key={current.id}
            section={current}
            index={tab}
            data={data}
            disabled={false}
            onChange={handleChange}
          />
        ) : (
          sections.map((section, index) => (
            <SectionCard
              key={section.id || index}
              section={section}
              index={index}
              data={data}
              disabled={false}
              onChange={handleChange}
            />
          ))
        )}

        {extras !== null && (
          <details
            className="cu-card p-4"
            open={schema.extra_collapsed === false}
          >
            <summary className="cursor-pointer text-xs font-medium text-[var(--cu-muted)] transition hover:text-foreground">
              {schema.extra_title || t('config_ui_extra_title', '其他配置（自动生成）')}
            </summary>
            <div className="mt-3">
              <ConfigForm
                data={extras}
                hints={hints || {}}
                onChange={(next) => onChange(overlayData(data, next))}
              />
            </div>
          </details>
        )}
      </div>
    </div>
  );
}
