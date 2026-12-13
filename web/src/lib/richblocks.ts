import type { AttachmentRecord } from '../types';
import { fileExt } from './files';

/**
 * Parser for the two "rich" fenced blocks the WebUI renders natively.
 *
 * The model is asked (see ``src/reply_blocks.py``) to answer with
 *
 * ```Quote
 * search_results:<title> ( <url> )
 * user_upload:<path>
 * ```
 *
 * and, after touching files,
 *
 * ```Product
 * - <path> (diff:+<added>, -<removed>)
 * ```
 *
 * Everything else stays ordinary Markdown. Parsing is deliberately forgiving:
 * the block arrives token by token while streaming, bullets are optional and
 * unknown lines degrade to a muted note instead of vanishing.
 */

export interface SearchRef {
  type: 'search';
  title: string;
  url: string;
}

export interface UploadRef {
  type: 'upload';
  path: string;
}

export interface NoteRef {
  type: 'note';
  text: string;
}

export type QuoteItem = SearchRef | UploadRef | NoteRef;

export interface ProductItem {
  path: string;
  added?: number;
  removed?: number;
  /** Free-form trailing note (``path (renamed)``) when no diff was given. */
  meta?: string;
}

export type RichSegment =
  | { type: 'markdown'; text: string }
  | { type: 'quote'; items: QuoteItem[]; complete: boolean }
  | { type: 'product'; items: ProductItem[]; complete: boolean };

const FENCE_OPEN = /^ {0,3}(`{3,})[ \t]*([A-Za-z][A-Za-z0-9_-]*)?[ \t]*$/;
const FENCE_CLOSE = /^ {0,3}`{3,}[ \t]*$/;
const RICH_TAGS = ['quote', 'product'];

const BULLET = /^([-*+•]|\d+[.)])\s+/;
const SEARCH_LINE = /^search_results?\s*:\s*(.+)$/i;
const UPLOAD_LINE = /^user_uploads?\s*:\s*(.+)$/i;
const DIFF_PAREN = /^(.*?)\s*\(\s*(?:diff\s*[:=]?\s*)?\+(\d+)\s*[,/ ]\s*[-−](\d+)\s*\)\s*$/i;
const DIFF_BARE = /^(.*?)\s*(?:diff\s*[:=]?\s*)?\+\s*(\d+)\s*[,/ ]\s*[-−](\d+)\s*$/i;
const META_PAREN = /^(.*?)\s*\(([^()]*)\)\s*$/;

/** ``image_<32 hex>.png`` is how uploads are persisted (see src/attachments.py). */
const UPLOAD_HASH = /_([0-9a-f]{32})(\.[^./\\]*)?$/i;
const IMAGE_EXT = ['PNG', 'JPG', 'JPEG', 'GIF', 'WEBP', 'BMP', 'SVG', 'AVIF', 'TIFF', 'ICO'];

function baseName(path: string): string {
  const parts = String(path || '').split(/[\\/]/);
  return parts[parts.length - 1] || '';
}

function stripQuotes(value: string): string {
  let v = (value || '').trim();
  const pairs: Array<[string, string]> = [
    ['`', '`'],
    ['"', '"'],
    ["'", "'"],
    ['“', '”'],
    ['‘', '’'],
  ];
  for (const [open, close] of pairs) {
    if (v.length >= 2 && v.startsWith(open) && v.endsWith(close)) {
      v = v.slice(open.length, v.length - close.length).trim();
    }
  }
  return v;
}

function hostOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, '');
  } catch {
    return url;
  }
}

function isImageName(name: string): boolean {
  return IMAGE_EXT.includes(fileExt(name));
}

/**
 * Convert a stored upload path into a servable attachment record.
 *
 * Uploads are saved as ``<original stem>_<uuid>.<ext>`` inside the shared
 * uploads dir, and ``/api/files/{name}`` serves exactly that basename, so the
 * whole record can be rebuilt client-side without a round trip.
 */
export function uploadDisplayName(path: string): string {
  const base = baseName(path);
  const m = UPLOAD_HASH.exec(base);
  if (!m) return base;
  return base.slice(0, m.index) + (m[2] || '') || base;
}

/** Whether ``path`` looks like a persisted upload (and is therefore servable). */
export function isUploadPath(path: string): boolean {
  return UPLOAD_HASH.test(baseName(path));
}

export function uploadAttachment(path: string): AttachmentRecord | null {
  const id = baseName(path);
  if (!id) return null;
  const name = uploadDisplayName(path) || id;
  return {
    id,
    name,
    url: `/api/files/${encodeURIComponent(id)}?name=${encodeURIComponent(name)}`,
    kind: isImageName(name) ? 'image' : 'file',
    size: null,
  };
}

export function parseQuoteLine(line: string): QuoteItem | null {
  let value = String(line || '').trim();
  if (!value) return null;
  value = value.replace(BULLET, '').trim();

  const search = SEARCH_LINE.exec(value);
  if (search) {
    const body = search[1].trim();
    const parenthesised = /^(.*?)\s*\(\s*(https?:\/\/[^\s()]+)\s*\)$/i.exec(body);
    if (parenthesised) {
      const url = parenthesised[2];
      return { type: 'search', title: stripQuotes(parenthesised[1]) || hostOf(url), url };
    }
    if (/^https?:\/\//i.test(body)) {
      return { type: 'search', title: hostOf(body), url: body };
    }
    return { type: 'note', text: stripQuotes(body) };
  }

  const upload = UPLOAD_LINE.exec(value);
  if (upload) {
    const path = stripQuotes(upload[1]);
    return path ? { type: 'upload', path } : null;
  }

  return { type: 'note', text: value };
}

export function parseProductLine(line: string): ProductItem | null {
  let value = String(line || '').trim();
  if (!value) return null;
  value = value.replace(BULLET, '').trim();
  if (!value) return null;

  const diff = DIFF_PAREN.exec(value) || DIFF_BARE.exec(value);
  if (diff) {
    return {
      path: stripQuotes(diff[1]),
      added: parseInt(diff[2], 10),
      removed: parseInt(diff[3], 10),
    };
  }

  const meta = META_PAREN.exec(value);
  if (meta) {
    return { path: stripQuotes(meta[1]), meta: meta[2].trim() };
  }

  return { path: stripQuotes(value) };
}

/** Drop a half-typed opening fence so streaming does not flash raw backticks. */
function stripPartialFence(text: string): string {
  const m = /(^|\n)[ \t]{0,3}`{3}[A-Za-z]*[ \t]*$/.exec(text);
  if (!m) return text;
  const token = m[0].slice(m[1].length).trim();
  const letters = token.replace(/^`+/, '').toLowerCase();
  if (letters && !RICH_TAGS.some((tag) => tag.startsWith(letters))) return text;
  return text.slice(0, m.index + m[1].length);
}

function dedupeQuote(items: QuoteItem[]): QuoteItem[] {
  const seen = new Set<string>();
  return items.filter((item) => {
    const key =
      item.type === 'search' ? `s:${item.url}` : item.type === 'upload' ? `u:${item.path}` : `n:${item.text}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

function dedupeProduct(items: ProductItem[]): ProductItem[] {
  const seen = new Set<string>();
  return items.filter((item) => {
    if (seen.has(item.path)) return false;
    seen.add(item.path);
    return true;
  });
}

/**
 * Split a reply into Markdown chunks and rich blocks. ``streaming`` keeps a
 * partially received block visible instead of hiding it until the fence closes.
 */
export function parseRichSegments(text: string, streaming = false): RichSegment[] {
  const source = streaming ? stripPartialFence(String(text || '')) : String(text || '');
  const segments: RichSegment[] = [];
  const lines = source.split('\n');
  let buffer: string[] = [];

  const flush = () => {
    const joined = buffer.join('\n');
    buffer = [];
    if (joined.trim()) segments.push({ type: 'markdown', text: joined });
  };

  for (let i = 0; i < lines.length; i++) {
    const open = FENCE_OPEN.exec(lines[i]);
    const tag = open && open[2] ? open[2].toLowerCase() : '';
    if (!open || !RICH_TAGS.includes(tag)) {
      buffer.push(lines[i]);
      continue;
    }

    let close = -1;
    for (let j = i + 1; j < lines.length; j++) {
      if (FENCE_CLOSE.test(lines[j])) {
        close = j;
        break;
      }
    }
    const body = lines.slice(i + 1, close === -1 ? lines.length : close);
    flush();

    if (tag === 'quote') {
      const items = dedupeQuote(
        body.map(parseQuoteLine).filter((item): item is QuoteItem => item !== null),
      );
      if (items.length) segments.push({ type: 'quote', items, complete: close !== -1 });
    } else {
      const items = dedupeProduct(
        body.map(parseProductLine).filter((item): item is ProductItem => item !== null),
      );
      if (items.length) segments.push({ type: 'product', items, complete: close !== -1 });
    }

    if (close === -1) return segments;
    i = close;
  }

  flush();
  return segments;
}

/** Whether ``text`` contains anything the rich renderer would beautify. */
export function hasRichBlocks(segments: RichSegment[]): boolean {
  return segments.some((seg) => seg.type !== 'markdown');
}

/**
 * Flatten rich blocks back into plain Markdown links, used for copy / export so
 * the user does not get raw ```Quote fences in the clipboard.
 */
export function richSegmentsToText(text: string): string {
  const segments = parseRichSegments(text, false);
  if (!hasRichBlocks(segments)) return text;
  return segments
    .map((seg) => {
      if (seg.type === 'markdown') return seg.text;
      if (seg.type === 'quote') {
        return seg.items
          .map((item) => {
            if (item.type === 'search') return `- [${item.title}](${item.url})`;
            if (item.type === 'upload') return `- ${uploadDisplayName(item.path)}`;
            return `- ${item.text}`;
          })
          .join('\n');
      }
      return seg.items
        .map((item) => {
          const diff =
            item.added != null || item.removed != null
              ? ` (+${item.added ?? 0}, -${item.removed ?? 0})`
              : item.meta
                ? ` (${item.meta})`
                : '';
          return `- ${item.path}${diff}`;
        })
        .join('\n');
    })
    .join('\n\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}
