import { useLayoutEffect, useRef, type ReactNode } from 'react';
import { Switch } from '@heroui/react';
import { t } from '../../lib/i18n';

type Path = (string | number)[];

function setAt(root: unknown, path: Path, value: unknown): unknown {
  const clone: any = Array.isArray(root) ? root.slice() : { ...(root as object) };
  let node: any = clone;
  for (let i = 0; i < path.length - 1; i++) {
    const k = path[i];
    node[k] = Array.isArray(node[k]) ? node[k].slice() : { ...node[k] };
    node = node[k];
  }
  node[path[path.length - 1]] = value;
  return clone;
}

function blankLike(value: unknown): unknown {
  if (Array.isArray(value)) return [];
  if (value && typeof value === 'object') {
    const out: Record<string, unknown> = {};
    Object.keys(value as object).forEach((k) => {
      out[k] = blankLike((value as Record<string, unknown>)[k]);
    });
    return out;
  }
  if (typeof value === 'number') return 0;
  if (typeof value === 'boolean') return false;
  return '';
}

function cfgPathKey(path: Path): string {
  let out = '';
  path.forEach((part) => {
    if (typeof part === 'number') out += `[${part}]`;
    else out += (out ? '.' : '') + part;
  });
  return out;
}

export function ConfigForm({
  data,
  hints,
  onChange,
}: {
  data: unknown;
  hints: Record<string, string>;
  onChange: (data: unknown) => void;
}): ReactNode {
  const update = (path: Path, value: unknown) => onChange(setAt(data, path, value));
  if (Array.isArray(data)) {
    return <ConfigList items={data} path={[]} hints={hints} onUpdate={update} title="" />;
  }
  if (data && typeof data === 'object') {
    return <ConfigGroup obj={data as Record<string, unknown>} path={[]} hints={hints} onUpdate={update} />;
  }
  return <div className="text-sm text-muted">{t('settings_form_unsupported', 'This format cannot be edited visually; use Source mode.')}</div>;
}

function Hint({ path, hints }: { path: Path; hints: Record<string, string> }) {
  const hint = hints[cfgPathKey(path)];
  if (!hint) return null;
  return <div className="mt-1 text-[11px] leading-relaxed text-muted">{hint}</div>;
}

function ConfigGroup({
  obj,
  path,
  hints,
  onUpdate,
}: {
  obj: Record<string, unknown>;
  path: Path;
  hints: Record<string, string>;
  onUpdate: (path: Path, value: unknown) => void;
}): ReactNode {
  return (
    <div className="flex flex-col gap-3">
      {Object.keys(obj).map((k) => (
        <ConfigField key={k} fieldKey={k} value={obj[k]} path={[...path, k]} hints={hints} onUpdate={onUpdate} />
      ))}
    </div>
  );
}

function ConfigList({
  items,
  path,
  hints,
  onUpdate,
  title,
}: {
  items: unknown[];
  path: Path;
  hints: Record<string, string>;
  onUpdate: (path: Path, value: unknown) => void;
  title: string;
}): ReactNode {
  return (
    <div className="flex flex-col gap-2">
      {title && <div className="text-xs font-semibold text-foreground">{title}</div>}
      <Hint path={path} hints={hints} />
      {items.map((item, index) => (
        <div key={index} className="flex items-start gap-2 rounded-lg border border-border p-2">
          <div className="min-w-0 flex-1">
            {item !== null && typeof item === 'object' ? (
              <ConfigGroup obj={item as Record<string, unknown>} path={[...path, index]} hints={hints} onUpdate={onUpdate} />
            ) : (
              <TextControl value={item} path={[...path, index]} onUpdate={onUpdate} />
            )}
          </div>
          <button
            type="button"
            className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-muted transition hover:bg-default-hover hover:text-danger"
            onClick={() => {
              const next = items.slice();
              next.splice(index, 1);
              onUpdate(path, next);
            }}
          >
            &times;
          </button>
        </div>
      ))}
      <button
        type="button"
        className="self-start rounded-lg border border-dashed border-border px-3 py-1.5 text-xs text-muted transition hover:bg-surface-hover hover:text-foreground"
        onClick={() => {
          const template = items.length ? items[0] : '';
          const next = items.slice();
          next.push(blankLike(template));
          onUpdate(path, next);
        }}
      >
        + {t('settings_add_item', 'Add item')}
      </button>
    </div>
  );
}

function TextControl({
  value,
  path,
  onUpdate,
}: {
  value: unknown;
  path: Path;
  onUpdate: (path: Path, value: unknown) => void;
}): ReactNode {
  const ref = useRef<HTMLTextAreaElement>(null);

  // 按内容自动撑高：rows={1} 是起手高度，真正的高度在这里根据 scrollHeight 计算。
  // 用 useLayoutEffect 监听 value，保证「加载已有配置 / 重置 / 外部赋值」时也能撑开，
  // 而不是只在手动输入（onInput）时才生效。
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = 'auto';
    // 上限跟随窗口高度，确保永远不会撑出设置面板；内容过多时框内滚动。
    const maxH = Math.min(320, Math.round(window.innerHeight * 0.45));
    el.style.height = Math.min(el.scrollHeight, maxH) + 'px';
  }, [value]);

  return (
    <textarea
      ref={ref}
      rows={1}
      spellCheck={false}
      className="block w-full resize-none overflow-y-auto rounded-lg border border-border bg-field px-2 py-1 text-sm leading-relaxed outline-none focus:border-accent"
      value={value === null || value === undefined ? '' : String(value)}
      onChange={(e) => onUpdate(path, e.target.value)}
    />
  );
}

function ConfigField({
  fieldKey,
  value,
  path,
  hints,
  onUpdate,
}: {
  fieldKey: string;
  value: unknown;
  path: Path;
  hints: Record<string, string>;
  onUpdate: (path: Path, value: unknown) => void;
}): ReactNode {
  if (Array.isArray(value)) {
    return <ConfigList items={value} path={path} hints={hints} onUpdate={onUpdate} title={fieldKey} />;
  }
  if (value !== null && typeof value === 'object') {
    return (
      <div className="rounded-xl border border-border p-3">
        <div className="mb-2 text-xs font-semibold text-foreground">{fieldKey}</div>
        <Hint path={path} hints={hints} />
        <ConfigGroup obj={value as Record<string, unknown>} path={path} hints={hints} onUpdate={onUpdate} />
      </div>
    );
  }

  return (
    <div className="flex items-start gap-3">
      <label className="w-40 shrink-0 pt-1.5 text-xs text-muted">{fieldKey}</label>
      <div className="min-w-0 flex-1">
        {typeof value === 'boolean' ? (
          <Switch isSelected={value} size="sm" onChange={(v) => onUpdate(path, v)}>
            <Switch.Content>
              <Switch.Control>
                <Switch.Thumb />
              </Switch.Control>
            </Switch.Content>
          </Switch>
        ) : typeof value === 'number' ? (
          <input
            type="number"
            className="w-40 rounded-lg border border-border bg-field px-2 py-1 text-sm outline-none focus:border-accent"
            value={String(value)}
            onChange={(e) => {
              const n = Number(e.target.value);
              onUpdate(path, e.target.value === '' || isNaN(n) ? 0 : n);
            }}
          />
        ) : (
          <TextControl value={value} path={path} onUpdate={onUpdate} />
        )}
        <Hint path={path} hints={hints} />
      </div>
    </div>
  );
}
