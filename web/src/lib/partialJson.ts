/**
 * Reading a JSON object that is still being written.
 *
 * Tool arguments arrive as a stream of fragments, so the text we hold at any
 * moment is invalid JSON: a string may be missing its closing quote, the tail
 * may stop in the middle of an escape, keys may be half-spelled. Parsing is
 * therefore impossible — but the *fields written so far* are exactly what a
 * live preview needs.
 *
 * ``partialFields`` walks the text once and returns the top-level string
 * fields it has seen. It understands enough of the syntax to be safe: strings
 * are consumed whole (so a ``"path"`` quoted inside a ``content`` value cannot
 * be mistaken for a real key) and nesting is tracked so only root fields are
 * reported. An unterminated string is returned with ``done: false`` — that is
 * the value currently being typed.
 */

export interface PartialString {
  value: string;
  /** False while the closing quote has not arrived yet. */
  done: boolean;
}

function skipWs(src: string, from: number): number {
  let i = from;
  while (i < src.length && /\s/.test(src[i])) i += 1;
  return i;
}

/** Decode the escape sequences of a JSON string, tolerating a cut-off tail. */
export function decodeLoose(src: string): string {
  if (!src.includes('\\')) return src;
  let out = '';
  for (let i = 0; i < src.length; i += 1) {
    const ch = src[i];
    if (ch !== '\\') {
      out += ch;
      continue;
    }
    const next = src[i + 1];
    switch (next) {
      case 'n':
        out += '\n';
        break;
      case 't':
        out += '\t';
        break;
      case 'r':
        out += '\r';
        break;
      case 'b':
        out += '\b';
        break;
      case 'f':
        out += '\f';
        break;
      case 'u': {
        const hex = src.slice(i + 2, i + 6);
        if (/^[0-9a-fA-F]{4}$/.test(hex)) {
          out += String.fromCharCode(parseInt(hex, 16));
          i += 4;
        }
        break;
      }
      case undefined:
        // The escape is cut in half: emit nothing until its second half lands,
        // so a growing preview never flashes a stray backslash.
        break;
      default:
        // ``\"``, ``\\``, ``\/`` and anything else: keep the literal character.
        out += next;
        break;
    }
    i += 1;
  }
  return out;
}

/** Top-level string fields recovered from an incomplete JSON object. */
export function partialFields(raw: string): Map<string, PartialString> {
  const out = new Map<string, PartialString>();
  let i = 0;
  let depth = 0;
  let key: string | null = null;

  while (i < raw.length) {
    const ch = raw[i];
    if (ch === '{' || ch === '[') {
      depth += 1;
      key = null;
      i += 1;
      continue;
    }
    if (ch === '}' || ch === ']') {
      depth = Math.max(0, depth - 1);
      key = null;
      i += 1;
      continue;
    }
    if (ch === ',' || ch === ':') {
      if (ch === ',') key = null;
      i += 1;
      continue;
    }
    if (ch !== '"') {
      i += 1;
      continue;
    }
    // Read a string; a stream that is cut off simply has no closing quote.
    let j = i + 1;
    let closed = false;
    while (j < raw.length) {
      if (raw[j] === '\\') {
        j += 2;
        continue;
      }
      if (raw[j] === '"') {
        closed = true;
        break;
      }
      j += 1;
    }
    const value = decodeLoose(raw.slice(i + 1, Math.min(j, raw.length)));
    if (!closed) {
      if (depth === 1 && key !== null) out.set(key, { value, done: false });
      break;
    }
    const after = skipWs(raw, j + 1);
    if (depth === 1 && raw[after] === ':') {
      key = value;
      i = after + 1;
      continue;
    }
    if (depth === 1 && key !== null) out.set(key, { value, done: true });
    key = null;
    i = j + 1;
  }
  return out;
}
