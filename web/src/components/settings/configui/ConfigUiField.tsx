import { t } from '../../../lib/i18n';
import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { Switch } from '@heroui/react';
import { ConfigForm } from '../ConfigForm';
import type { ConfigUiField } from './types';
import {
  clone,
  getAt,
  humanize,
  isPlainObject,
  normalizeField,
  normalizeOptions,
  parsePath,
  type Path,
} from './schema';

const inputCls =
  'w-full rounded-[var(--cu-radius)] border border-border bg-field px-2.5 py-1.5 text-sm text-foreground outline-none transition focus:border-[var(--cu-accent)] disabled:cursor-not-allowed disabled:opacity-50';

const monoCls = 'font-mono text-[12px] leading-relaxed';

export function widthClass(field: ConfigUiField): string {
  switch (field.width) {
    case 'full':
      return 'md:col-span-6';
    case 'third':
      return 'md:col-span-2';
    case 'auto':
      return 'md:col-span-6';
    case 'half':
    default:
      return 'md:col-span-3';
  }
}

function blankLike(value: unknown): unknown {
  if (Array.isArray(value)) return [];
  if (isPlainObject(value)) {
    const out: Record<string, unknown> = {};
    Object.entries(value).forEach(([key, child]) => {
      out[key] = blankLike(child);
    });
    return out;
  }
  if (typeof value === 'number') return 0;
  if (typeof value === 'boolean') return false;
  return '';
}

function coerceLike(original: unknown, text: string): unknown {
  if (typeof original === 'number') {
    const num = Number(text);
    return text !== '' && !Number.isNaN(num) ? num : text;
  }
  if (typeof original === 'boolean') return text === 'true';
  return text;
}

/* ------------------------------------------------------------------ pieces */

function Label({ field }: { field: ConfigUiField }): ReactNode {
  return (
    <div className="mb-1.5 flex items-center gap-2">
      <span className="text-xs font-medium text-foreground">
        {field.label || humanize(field.key)}
      </span>
      {field.badge && (
        <span className="cu-badge rounded-full px-1.5 py-px text-[10px] font-medium">
          {field.badge}
        </span>
      )}
      {field.show_key && field.key && (
        <code className="ml-auto truncate text-[10px] text-[var(--cu-muted)]">{field.key}</code>
      )}
    </div>
  );
}

function Help({ field }: { field: ConfigUiField }): ReactNode {
  if (!field.help) return null;
  return (
    <div className="mt-1 text-[11px] leading-relaxed text-[var(--cu-muted)]">{field.help}</div>
  );
}

function AutoTextarea({
  value,
  onChange,
  disabled,
  rows,
  mono,
  placeholder,
}: {
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
  rows?: number;
  mono?: boolean;
  placeholder?: string;
}): ReactNode {
  const ref = useRef<HTMLTextAreaElement>(null);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = 'auto';
    const max = Math.min(420, Math.round(window.innerHeight * 0.5));
    el.style.height = `${Math.min(el.scrollHeight, max)}px`;
  }, [value, rows]);

  return (
    <textarea
      ref={ref}
      rows={rows || 1}
      spellCheck={false}
      disabled={disabled}
      placeholder={placeholder}
      className={`${inputCls} resize-none overflow-y-auto ${mono ? monoCls : ''}`}
      value={value}
      onChange={(event) => onChange(event.target.value)}
    />
  );
}

function TagsInput({
  value,
  onChange,
  disabled,
  placeholder,
}: {
  value: unknown;
  onChange: (value: unknown) => void;
  disabled?: boolean;
  placeholder?: string;
}): ReactNode {
  const items = Array.isArray(value) ? value : [];
  const [draft, setDraft] = useState('');

  const add = () => {
    const text = draft.trim();
    if (!text) return;
    onChange([...items, text]);
    setDraft('');
  };

  return (
    <div className={`${inputCls} flex min-h-9 flex-wrap items-center gap-1.5 py-1.5`}>
      {items.map((item, index) => (
        <span
          key={`${String(item)}-${index}`}
          className="inline-flex items-center gap-1 rounded-full bg-default px-2 py-0.5 text-xs text-foreground"
        >
          {String(item)}
          <button
            type="button"
            disabled={disabled}
            className="text-[var(--cu-muted)] transition hover:text-danger"
            onClick={() => {
              const next = items.slice();
              next.splice(index, 1);
              onChange(next);
            }}
          >
            &times;
          </button>
        </span>
      ))}
      <input
        className="min-w-24 flex-1 bg-transparent px-1 text-sm outline-none placeholder:text-[var(--cu-muted)]"
        disabled={disabled}
        value={draft}
        placeholder={items.length
          ? ''
          : placeholder || t('config_ui_add_hint', '输入后按回车添加')}
        onChange={(event) => setDraft(event.target.value)}
        onBlur={add}
        onKeyDown={(event) => {
          if (event.key === 'Enter' || event.key === ',') {
            event.preventDefault();
            add();
          } else if (event.key === 'Backspace' && !draft && items.length) {
            onChange(items.slice(0, -1));
          }
        }}
      />
    </div>
  );
}

function JsonInput({
  value,
  onChange,
  disabled,
  placeholder,
}: {
  value: unknown;
  onChange: (value: unknown) => void;
  disabled?: boolean;
  placeholder?: string;
}): ReactNode {
  const [text, setText] = useState(() => JSON.stringify(value ?? null, null, 2));
  const [error, setError] = useState('');

  useEffect(() => {
    setText(JSON.stringify(value ?? null, null, 2));
    setError('');
  }, [value]);

  return (
    <div>
      <AutoTextarea
        value={text}
        mono
        rows={4}
        disabled={disabled}
        placeholder={placeholder}
        onChange={(next) => {
          setText(next);
          try {
            const parsed = JSON.parse(next);
            setError('');
            onChange(parsed);
          } catch {
            setError(t('config_ui_json_incomplete', 'JSON 格式不完整，修改尚未写入配置'));
          }
        }}
      />
      {error && <div className="mt-1 text-[11px] text-warning">{error}</div>}
    </div>
  );
}

function PasswordInput({
  value,
  onChange,
  disabled,
  placeholder,
}: {
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
  placeholder?: string;
}): ReactNode {
  const [show, setShow] = useState(false);
  return (
    <div className="relative">
      <input
        type={show ? 'text' : 'password'}
        className={`${inputCls} pr-14`}
        value={value}
        disabled={disabled}
        placeholder={placeholder}
        spellCheck={false}
        onChange={(event) => onChange(event.target.value)}
      />
      <button
        type="button"
        className="absolute inset-y-0 right-0 px-3 text-[11px] text-[var(--cu-muted)] transition hover:text-foreground"
        onClick={() => setShow((prev) => !prev)}
      >
        {show ? t('config_ui_hide', '隐藏') : t('config_ui_show', '显示')}
      </button>
    </div>
  );
}

function ListField({
  field,
  data,
  path,
  disabled,
  onChange,
}: {
  field: ConfigUiField;
  data: unknown;
  path: Path;
  disabled: boolean;
  onChange: (path: Path, value: unknown) => void;
}): ReactNode {
  const value = getAt(data, path);
  const items = Array.isArray(value) ? value : [];
  const subFields = field.items || [];
  const scalarsOnly = items.length > 0 && items.every((item) => !isPlainObject(item) && !Array.isArray(item));

  const setItems = (next: unknown[]) => onChange(path, next);

  return (
    <div className="flex flex-col gap-2">
      {items.map((item, index) => (
        <div
          key={index}
          className="rounded-[var(--cu-radius)] border border-[var(--cu-border)] bg-field p-2.5"
        >
          <div className="mb-1.5 flex items-center justify-between">
            <span className="text-[11px] font-medium text-[var(--cu-muted)]">#{index + 1}</span>
            <button
              type="button"
              disabled={disabled}
              className="rounded-md px-1.5 text-sm text-[var(--cu-muted)] transition hover:bg-default hover:text-danger"
              onClick={() => {
                const next = items.slice();
                next.splice(index, 1);
                setItems(next);
              }}
            >
              &times;
            </button>
          </div>

          {subFields.length ? (
            <div className="grid grid-cols-1 gap-2 md:grid-cols-6">
              {subFields.map((sub) => {
                const subPath = [...path, index, ...parsePath(sub.key)];
                return (
                  <ConfigUiFieldView
                    key={sub.key}
                    field={normalizeField(sub, getAt(data, subPath))}
                    data={data}
                    path={subPath}
                    disabled={disabled}
                    onChange={onChange}
                    compact
                    className={widthClass(sub)}
                  />
                );
              })}
            </div>
          ) : scalarsOnly ? (
            <input
              className={inputCls}
              disabled={disabled}
              value={item === null || item === undefined ? '' : String(item)}
              onChange={(event) => {
                const next = items.slice();
                next[index] = coerceLike(item, event.target.value);
                setItems(next);
              }}
            />
          ) : (
            <ConfigForm
              data={item}
              hints={{}}
              onChange={(nextItem) => {
                const next = items.slice();
                next[index] = nextItem;
                setItems(next);
              }}
            />
          )}
        </div>
      ))}

      <button
        type="button"
        disabled={disabled}
        className="self-start rounded-[var(--cu-radius)] border border-dashed border-[var(--cu-border)] px-3 py-1.5 text-xs text-[var(--cu-muted)] transition hover:bg-default hover:text-foreground"
        onClick={() => {
          const template = items.length ? items[0] : subFields.length ? {} : '';
          setItems([...items, clone(blankLike(template))]);
        }}
      >
        + {t('config_ui_add_item', '添加一项')}
      </button>
    </div>
  );
}

/* ------------------------------------------------------------------- field */

export function ConfigUiFieldView({
  field,
  data,
  path,
  disabled,
  onChange,
  compact,
  className = '',
}: {
  field: ConfigUiField;
  data: unknown;
  path: Path;
  disabled: boolean;
  onChange: (path: Path, value: unknown) => void;
  compact?: boolean;
  className?: string;
}): ReactNode {
  const rawValue = getAt(data, path);
  // Schema defaults are for display only: an untouched field never gets written
  // into the file, so the plugin's own code defaults stay authoritative.
  const value = rawValue === undefined && field.default !== undefined ? field.default : rawValue;
  const isDisabled = disabled || !!field.readonly;
  const options = normalizeOptions(field);
  const set = (next: unknown) => onChange(path, next);

  if (field.type === 'static') {
    return (
      <div className={className} data-cu-field={field.key}>
        {field.label && <Label field={field} />}
        <div className="whitespace-pre-wrap text-xs leading-relaxed text-[var(--cu-muted)]">
          {field.text || field.help}
        </div>
      </div>
    );
  }

  let control: ReactNode = null;

  switch (field.type) {
    case 'switch':
      control = (
        <Switch
          isSelected={!!value}
          isDisabled={isDisabled}
          size="sm"
          onChange={(selected: boolean) => set(selected)}
        >
          <Switch.Content>
            <Switch.Control>
              <Switch.Thumb />
            </Switch.Control>
          </Switch.Content>
        </Switch>
      );
      break;

    case 'select':
      control = (() => {
        const current = options.findIndex((option) => String(option.value) === String(value));
        return (
          <select
            className={inputCls}
            disabled={isDisabled}
            value={current}
            onChange={(event) => {
              const index = Number(event.target.value);
              if (index >= 0 && options[index]) set(options[index].value);
            }}
          >
            {current < 0 && (
              <option value={-1}>{value === undefined || value === null ? '—' : String(value)}</option>
            )}
            {options.map((option, index) => (
              <option key={`${String(option.value)}-${index}`} value={index}>
                {option.label}
              </option>
            ))}
          </select>
        );
      })();
      break;

    case 'radio':
      control = (
        <div className="flex flex-wrap gap-1.5">
          {options.map((option, index) => {
            const active = String(option.value) === String(value);
            return (
              <button
                key={`${String(option.value)}-${index}`}
                type="button"
                disabled={isDisabled}
                className={`rounded-[var(--cu-radius)] border px-2.5 py-1 text-xs transition ${
                  active
                    ? 'border-[var(--cu-accent)] bg-[var(--cu-accent)] text-[var(--cu-accent-fg)]'
                    : 'border-[var(--cu-border)] text-[var(--cu-muted)] hover:bg-default hover:text-foreground'
                }`}
                onClick={() => set(option.value)}
              >
                {option.label}
              </button>
            );
          })}
        </div>
      );
      break;

    case 'slider':
      control = (
        <div className="flex items-center gap-3">
          <input
            type="range"
            className="h-1.5 flex-1 cursor-pointer accent-[var(--cu-accent)]"
            disabled={isDisabled}
            min={field.min ?? 0}
            max={field.max ?? 100}
            step={field.step ?? 1}
            value={Number(value ?? field.min ?? 0)}
            onChange={(event) => set(Number(event.target.value))}
          />
          <input
            type="number"
            className={`${inputCls} w-20`}
            disabled={isDisabled}
            min={field.min}
            max={field.max}
            step={field.step ?? 1}
            value={Number(value ?? 0)}
            onChange={(event) => {
              const num = Number(event.target.value);
              set(Number.isNaN(num) ? 0 : num);
            }}
          />
          {field.unit && <span className="text-xs text-[var(--cu-muted)]">{field.unit}</span>}
        </div>
      );
      break;

    case 'number':
      control = (
        <div className="flex items-center gap-2">
          <input
            type="number"
            className={`${inputCls} w-40`}
            disabled={isDisabled}
            placeholder={field.placeholder}
            min={field.min}
            max={field.max}
            step={field.step}
            value={value === null || value === undefined ? '' : String(value)}
            onChange={(event) => {
              const text = event.target.value;
              if (text === '') {
                set(field.nullable ? null : 0);
                return;
              }
              const num = Number(text);
              set(Number.isNaN(num) ? 0 : num);
            }}
          />
          {field.unit && <span className="text-xs text-[var(--cu-muted)]">{field.unit}</span>}
        </div>
      );
      break;

    case 'password':
      control = (
        <PasswordInput
          value={value === null || value === undefined ? '' : String(value)}
          disabled={isDisabled}
          placeholder={field.placeholder}
          onChange={set}
        />
      );
      break;

    case 'textarea':
    case 'code':
      control = (
        <AutoTextarea
          value={value === null || value === undefined ? '' : String(value)}
          disabled={isDisabled}
          rows={field.rows || (field.type === 'code' ? 6 : 2)}
          mono={field.type === 'code' || field.monospace}
          placeholder={field.placeholder}
          onChange={(text) => set(field.nullable && text === '' ? null : text)}
        />
      );
      break;

    case 'tags':
      control = (
        <TagsInput
          value={value}
          disabled={isDisabled}
          placeholder={field.placeholder}
          onChange={set}
        />
      );
      break;

    case 'list':
      control = (
        <ListField
          field={field}
          data={data}
          path={path}
          disabled={isDisabled}
          onChange={onChange}
        />
      );
      break;

    case 'json':
      control = (
        <JsonInput
          value={value}
          disabled={isDisabled}
          placeholder={field.placeholder}
          onChange={set}
        />
      );
      break;

    case 'color':
      control = (
        <div className="flex items-center gap-2">
          <input
            type="color"
            className="h-9 w-12 cursor-pointer rounded-[var(--cu-radius)] border border-[var(--cu-border)] bg-field p-0.5"
            disabled={isDisabled}
            value={typeof value === 'string' && /^#[0-9a-f]{6}$/i.test(value) ? value : '#7c5cff'}
            onChange={(event) => set(event.target.value)}
          />
          <input
            className={`${inputCls} font-mono`}
            disabled={isDisabled}
            placeholder="#7c5cff"
            value={value === null || value === undefined ? '' : String(value)}
            onChange={(event) => set(event.target.value)}
          />
        </div>
      );
      break;

    case 'text':
    default:
      control = (
        <input
          type="text"
          className={`${inputCls} ${field.monospace ? monoCls : ''}`}
          disabled={isDisabled}
          placeholder={field.placeholder}
          spellCheck={false}
          value={value === null || value === undefined ? '' : String(value)}
          onChange={(event) => set(field.nullable && event.target.value === '' ? null : event.target.value)}
        />
      );
      break;
  }

  return (
    <div className={className} data-cu-field={field.key}>
      <Label field={field} />
      {control}
      <Help field={field} />
    </div>
  );
}
