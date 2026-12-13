import type {
  ConfigUiField,
  ConfigUiFieldType,
  ConfigUiOption,
  ConfigUiSchema,
  ConfigUiSection,
} from './types';

export type Path = (string | number)[];

/* ------------------------------------------------------------------ paths */

export function pathKey(path: Path): string {
  let out = '';
  path.forEach((part) => {
    if (typeof part === 'number') out += `[${part}]`;
    else out += (out ? '.' : '') + part;
  });
  return out;
}

/** `a.b[0].c` -> ['a', 'b', 0, 'c'] */
export function parsePath(key: string): Path {
  const parts: Path = [];
  String(key || '')
    .split('.')
    .forEach((chunk) => {
      const match = chunk.match(/^([^[\]]*)((?:\[\d+\])*)$/);
      if (!match) {
        if (chunk) parts.push(chunk);
        return;
      }
      if (match[1]) parts.push(match[1]);
      const indexes = match[2].match(/\d+/g) || [];
      indexes.forEach((idx) => parts.push(Number(idx)));
    });
  return parts;
}

export function isPlainObject(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

export function clone<T>(value: T): T {
  if (value === null || typeof value !== 'object') return value;
  return JSON.parse(JSON.stringify(value)) as T;
}

export function getAt(root: unknown, path: Path): unknown {
  let node: unknown = root;
  for (const part of path) {
    if (node === null || node === undefined) return undefined;
    node = (node as Record<string | number, unknown>)[part as string | number];
  }
  return node;
}

/** Immutable deep set: copies only the nodes along the path. */
export function setAt(root: unknown, path: Path, value: unknown): unknown {
  if (!path.length) return value;
  const [head, ...rest] = path;
  if (typeof head === 'number') {
    const arr = Array.isArray(root) ? root.slice() : [];
    arr[head] = setAt(arr[head], rest, value);
    return arr;
  }
  const obj: Record<string, unknown> = isPlainObject(root) ? { ...root } : {};
  obj[head] = setAt(obj[head], rest, value);
  return obj;
}

function deleteAt(root: unknown, path: Path): unknown {
  if (!path.length) return root;
  const [head, ...rest] = path;
  if (typeof head === 'number') {
    if (!Array.isArray(root)) return root;
    const arr = root.slice();
    if (!rest.length) return arr;
    arr[head] = deleteAt(arr[head], rest);
    return arr;
  }
  if (!isPlainObject(root)) return root;
  const obj: Record<string, unknown> = { ...root };
  if (!rest.length) delete obj[head];
  else obj[head] = deleteAt(obj[head], rest);
  return obj;
}

/* --------------------------------------------------------------- inference */

export function inferType(value: unknown): ConfigUiFieldType {
  if (typeof value === 'boolean') return 'switch';
  if (typeof value === 'number') return 'number';
  if (Array.isArray(value)) {
    const scalars = value.every(
      (item) => item === null || ['string', 'number', 'boolean'].includes(typeof item),
    );
    return scalars ? 'tags' : 'list';
  }
  if (isPlainObject(value)) return 'json';
  if (typeof value === 'string' && value.includes('\n')) return 'textarea';
  return 'text';
}

export function humanize(key: string): string {
  const last = key.split('.').pop() || key;
  const words = last.replace(/[_-]+/g, ' ').trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : key;
}

export function normalizeOptions(field: ConfigUiField): ConfigUiOption[] {
  const raw = field.options;
  if (!raw) return [];
  const entries: ConfigUiOption[] = [];
  if (Array.isArray(raw)) {
    raw.forEach((option) => {
      if (isPlainObject(option)) {
        const value = 'value' in option ? option.value : option.label;
        entries.push({
          value,
          label: String(option.label ?? value ?? ''),
          description: option.description ? String(option.description) : undefined,
        });
      } else {
        entries.push({ value: option, label: String(option) });
      }
    });
    return entries;
  }
  if (isPlainObject(raw)) {
    Object.entries(raw).forEach(([value, label]) => {
      entries.push({ value, label: String(label) });
    });
  }
  return entries;
}

export function normalizeField(field: ConfigUiField, value: unknown): ConfigUiField {
  return {
    width: 'half',
    ...field,
    type: field.type || inferType(value),
  };
}

export function normalizeSections(schema: ConfigUiSchema, data: unknown): ConfigUiSection[] {
  const declared: ConfigUiSection[] = [];
  if (Array.isArray(schema.sections)) {
    schema.sections.forEach((section, index) => {
      const fields = Array.isArray(section.fields) ? section.fields : [];
      declared.push({
        ...section,
        id: section.id || `section-${index}`,
        fields: fields.map((field) => normalizeField(field, getAt(data, parsePath(field.key)))),
      });
    });
  }
  if (Array.isArray(schema.fields) && schema.fields.length) {
    declared.push({
      id: 'fields',
      fields: schema.fields.map((field) => normalizeField(field, getAt(data, parsePath(field.key)))),
    });
  }
  return declared.filter((section) => section.fields.length > 0);
}

export function hasUiContent(schema: ConfigUiSchema | null | undefined): boolean {
  if (!schema) return false;
  const sections = Array.isArray(schema.sections) ? schema.sections : [];
  const fields = Array.isArray(schema.fields) ? schema.fields : [];
  return (
    sections.some((section) => Array.isArray(section.fields) && section.fields.length > 0) ||
    fields.length > 0
  );
}

/* -------------------------------------------------------- visible_if / etc */

const FALSY = new Set(['', 'false', 'no', 'off', '0', 'null', 'undefined']);

function literal(raw: string): unknown {
  const text = raw.trim();
  if (!text) return '';
  if (
    (text.startsWith('"') && text.endsWith('"')) ||
    (text.startsWith("'") && text.endsWith("'"))
  ) {
    return text.slice(1, -1);
  }
  if (text === 'true') return true;
  if (text === 'false') return false;
  if (text === 'null') return null;
  if (text === 'undefined') return undefined;
  const num = Number(text);
  if (text !== '' && !Number.isNaN(num)) return num;
  return text;
}

function compare(left: unknown, op: string, right: unknown): boolean {
  switch (op) {
    case '==':
      return typeof left === 'boolean' || typeof right === 'boolean'
        ? left === right
        : String(left) === String(right);
    case '!=':
      return typeof left === 'boolean' || typeof right === 'boolean'
        ? left !== right
        : String(left) !== String(right);
    case '>':
      return Number(left) > Number(right);
    case '>=':
      return Number(left) >= Number(right);
    case '<':
      return Number(left) < Number(right);
    case '<=':
      return Number(left) <= Number(right);
    default:
      return false;
  }
}

function evalTerm(term: string, data: unknown): boolean {
  let text = term.trim();
  if (!text) return true;
  let negate = false;
  while (text.startsWith('!')) {
    negate = !negate;
    text = text.slice(1).trim();
  }

  const match = text.match(/^([A-Za-z0-9_.[\]]+)\s*(==|!=|>=|<=|>|<)\s*(.*)$/);
  let result: boolean;
  if (match) {
    const value = getAt(data, parsePath(match[1]));
    result = compare(value, match[2], literal(match[3]));
  } else {
    const value = getAt(data, parsePath(text));
    result =
      typeof value === 'string'
        ? !FALSY.has(value.trim().toLowerCase())
        : Array.isArray(value)
          ? value.length > 0
          : !!value;
  }
  return negate ? !result : result;
}

/**
 * Minimal expression evaluator for `visible_if` / `disabled_if`.
 * Supports `a == 1`, `mode != "reverse"`, `!enabled`, and `&&` / `||` chains.
 */
export function evalCondition(expr: string | undefined | null, data: unknown): boolean {
  if (!expr) return true;
  return String(expr)
    .split('||')
    .some((part) => part.split('&&').every((term) => evalTerm(term, data)));
}

/* ------------------------------------------------------------ extra fields */

function pruneEmpty(value: unknown): unknown {
  if (!isPlainObject(value)) return value;
  const out: Record<string, unknown> = {};
  Object.entries(value).forEach(([key, child]) => {
    const pruned = pruneEmpty(child);
    if (isPlainObject(pruned) && Object.keys(pruned).length === 0) return;
    out[key] = pruned;
  });
  return out;
}

/** Everything the schema does not declare, so nothing becomes unreachable. */
export function undeclaredData(data: unknown, fields: ConfigUiField[]): unknown {
  if (!isPlainObject(data)) return null;
  let rest: unknown = clone(data);
  const paths = fields
    .map((field) => parsePath(field.key))
    .sort((a, b) => b.length - a.length);
  paths.forEach((path) => {
    rest = deleteAt(rest, path);
  });
  const pruned = pruneEmpty(rest);
  return isPlainObject(pruned) && Object.keys(pruned).length ? pruned : null;
}

/** Merge the auto-form's output back without touching declared leaves. */
export function overlayData(base: unknown, extra: unknown): unknown {
  if (!isPlainObject(base) || !isPlainObject(extra)) return base;
  const out: Record<string, unknown> = { ...base };
  Object.entries(extra).forEach(([key, value]) => {
    out[key] = isPlainObject(out[key]) && isPlainObject(value)
      ? overlayData(out[key], value)
      : clone(value);
  });
  return out;
}

/** Collect every declared key, including nested list sub-fields. */
export function declaredKeys(fields: ConfigUiField[]): ConfigUiField[] {
  const out: ConfigUiField[] = [];
  const walk = (list: ConfigUiField[]) => {
    list.forEach((field) => {
      out.push(field);
      if (Array.isArray(field.items)) walk(field.items);
    });
  };
  walk(fields);
  return out;
}

/* --------------------------------------------------------------- css scope */

function stripComments(css: string): string {
  return css.replace(/\/\*[\s\S]*?\*\//g, '');
}

function matchBrace(src: string, open: number): number {
  let depth = 0;
  for (let i = open; i < src.length; i += 1) {
    const ch = src[i];
    if (ch === '{') depth += 1;
    else if (ch === '}') {
      depth -= 1;
      if (depth === 0) return i;
    }
  }
  return -1;
}

function scopeSelector(selector: string, scope: string): string {
  const sel = selector.trim();
  if (!sel) return scope;
  if (sel.includes('&')) return sel.replace(/&/g, scope);
  if (sel === ':root' || sel === 'html' || sel === 'body') return scope;
  if (sel.startsWith(':root')) return scope + sel.slice(':root'.length);
  return `${scope} ${sel}`;
}

function scopeBlock(src: string, scope: string): string {
  let out = '';
  let i = 0;
  while (i < src.length) {
    const open = src.indexOf('{', i);
    if (open === -1) {
      out += src.slice(i);
      break;
    }
    const prelude = src.slice(i, open).trim();
    const close = matchBrace(src, open);
    if (close === -1) {
      out += src.slice(i);
      break;
    }
    const body = src.slice(open + 1, close);

    if (prelude.startsWith('@')) {
      const name = prelude.split(/\s+/)[0].toLowerCase();
      const nested = ['@media', '@supports', '@layer', '@container', '@scope'].includes(name);
      out += `${prelude}{${nested ? scopeBlock(body, scope) : body}}`;
    } else if (prelude) {
      const selectors = prelude
        .split(',')
        .map((sel) => scopeSelector(sel, scope))
        .join(', ');
      out += `${selectors}{${body}}`;
    }
    i = close + 1;
  }
  return out;
}

/** Prefix every rule with `scope` so a plugin's CSS can't leak into the app. */
export function scopeCss(css: string, scope: string): string {
  if (!css || !css.trim()) return '';
  const cleaned = stripComments(css).replace(/@(import|charset|namespace)[^;]*;/gi, '');
  return scopeBlock(cleaned, scope);
}
