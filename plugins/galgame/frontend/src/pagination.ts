/**
 * Page splitting for the dialogue box.
 *
 * Long narration used to fill the whole box; a visual novel shows 1~2 lines at
 * a time and waits for a click. The DOM part (measuring real line breaks) lives
 * in ``DialogBox.vue``; everything here is pure so it can be reasoned about.
 */

/** Measures how many visual lines ``text[start..end)`` occupies. */
export interface LineMeasurer {
  count(start: number, end: number): number;
}

const SENTENCE_END = "。！？!?…；;";
const SOFT_BREAK = "，、,:：—";
const OPENING = "（(「『";

/** Never cut a surrogate pair in half. */
export function safeEnd(body: string, index: number): number {
  const position = Math.max(1, Math.min(index, body.length));
  if (position <= 0 || position >= body.length) return position;
  const code = body.charCodeAt(position - 1);
  if (code >= 0xd800 && code <= 0xdbff) {
    return Math.min(body.length, position + 1);
  }
  return position;
}

/**
 * Prefer ending a page on a sentence; never leave a comma (or an opening
 * bracket) dangling at the end of a page.
 */
export function trimBreak(body: string, end: number, start: number): number {
  const floor = Math.max(start + 1, end - 14);
  for (let index = end; index > floor; index -= 1) {
    if (SENTENCE_END.includes(body[index - 1])) return safeEnd(body, index);
  }
  for (let index = end; index > floor; index -= 1) {
    const char = body[index - 1];
    if (!SOFT_BREAK.includes(char) && !OPENING.includes(char)) {
      return safeEnd(body, index);
    }
  }
  return safeEnd(body, end);
}

/** Text fallback when the box has no measurable width (e.g. before layout). */
export function chunkByLength(text: string, maxLines: number): string[] {
  const perPage = Math.max(16, maxLines * 30);
  const pages: string[] = [];
  for (let index = 0; index < text.length; index += perPage) {
    pages.push(text.slice(index, index + perPage));
  }
  return pages.length ? pages : [text];
}

/**
 * Cut ``text`` into pages of at most ``maxLines`` visual lines.
 *
 * Binary-searches the furthest offset that still fits, so the number of
 * measurement calls stays tiny even for a very long line.
 */
export function splitPages(
  text: string,
  measurer: LineMeasurer | null,
  maxLines: number
): string[] {
  const body = String(text || "");
  if (!body) return [""];
  const lines = Math.max(1, maxLines || 1);
  if (!measurer) return chunkByLength(body, lines);
  const pages: string[] = [];
  const total = body.length;
  let start = 0;
  while (start < total && pages.length < 80) {
    let low = start + 1;
    let high = total;
    let best = start + 1;
    while (low <= high) {
      const middle = Math.floor((low + high) / 2);
      const probe = safeEnd(body, middle);
      if (measurer.count(start, probe) <= lines) {
        best = Math.max(best, probe);
        low = middle + 1;
      } else {
        high = middle - 1;
      }
    }
    const end = Math.max(start + 1, trimBreak(body, best, start));
    pages.push(body.slice(start, end));
    start = end;
  }
  if (start < total) pages.push(body.slice(start));
  return pages.length ? pages : [body];
}
