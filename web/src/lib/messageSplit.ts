import type { MessagePart } from '../types';

/**
 * Control marker the model may put on its own line to start a new bubble.
 * The same token is used by the QQ adapter's explicit segmentation marker, so
 * one persona prompt can teach both frontends the same convention.
 *
 * Matching is deliberately tolerant: models happily emit ``[ split ]`` or
 * ``【SPLIT】``, so both bracket styles and inner whitespace are accepted.
 */
export const SPLIT_MARKER = '[SPLIT]';

const SPLIT_RE = /[\[【]\s*S\s*P\s*L\s*I\s*T\s*[\]】]/gi;
const SPLIT_TEST = /[\[【]\s*S\s*P\s*L\s*I\s*T\s*[\]】]/i;

/**
 * Inline sticker marker. The stickers plugin teaches the model to write this
 * in chat modes (``[Sticker:开心]``); QQ resolves it into a real sticker
 * message. The WebUI now does the same: the marker becomes its own bubble, and
 * its image is resolved by ``/api/stickers/inline``.
 */
const STICKER_RE = /[\[【]\s*(?:Sticker|表情包)\s*[:：]\s*([^\]】\n]+?)\s*[\]】]/gi;
const STICKER_TEST = /[\[【]\s*(?:Sticker|表情包)\s*[:：]\s*([^\]】\n]+?)\s*[\]】]/i;

type AnswerPart = Extract<MessagePart, { type: 'answer' }>;
type StickerPart = Extract<MessagePart, { type: 'sticker' }>;

export interface TextSplit {
  /** Trimmed, non-empty pieces in display order. */
  pieces: string[];
  /** Whether the marker was actually present in the text. */
  found: boolean;
}

/** Cheap pre-check used by the streaming reducer. */
export function containsSplitMarker(text: string): boolean {
  return SPLIT_TEST.test(text || '');
}

export function containsStickerMarker(text: string): boolean {
  return STICKER_TEST.test(text || '');
}

/** Whether either reply marker has fully arrived (partial markers stay text). */
export function containsReplyMarker(text: string): boolean {
  return containsSplitMarker(text) || containsStickerMarker(text);
}

/**
 * Split one answer string on the marker. Text without a marker is returned
 * untouched (including its original whitespace), so ordinary replies render
 * exactly as before.
 */
export function splitMessageText(text: string): TextSplit {
  const raw = text ?? '';
  if (!raw) return { pieces: [raw], found: false };
  const pieces = raw.split(SPLIT_RE);
  if (pieces.length === 1) return { pieces: [raw], found: false };
  return {
    pieces: pieces.map((piece) => piece.trim()).filter(Boolean),
    found: true,
  };
}

type StickerSegment =
  | { type: 'text'; text: string }
  | { type: 'sticker'; query: string };

/** Break a text run into literal text and sticker markers, dropping markers. */
function splitStickerText(text: string): { segments: StickerSegment[]; found: boolean } {
  const raw = text ?? '';
  const segments: StickerSegment[] = [];
  let last = 0;
  let found = false;
  const matcher = new RegExp(STICKER_RE.source, 'gi');
  let match: RegExpExecArray | null;
  while ((match = matcher.exec(raw))) {
    found = true;
    const before = raw.slice(last, match.index).trim();
    if (before) segments.push({ type: 'text', text: before });
    const query = (match[1] || '').trim();
    if (query) segments.push({ type: 'sticker', query });
    last = matcher.lastIndex;
  }
  if (!found) return { segments: [{ type: 'text', text: raw }], found: false };
  const after = raw.slice(last).trim();
  if (after) segments.push({ type: 'text', text: after });
  return { segments, found: true };
}

/** Split one answer part, keeping its id for the first resulting text bubble. */
export function splitAnswerPart(part: AnswerPart, makeId: () => string): MessagePart[] {
  const { pieces, found: splitFound } = splitMessageText(part.text);
  const chunks = splitFound ? pieces : [part.text];
  const out: MessagePart[] = [];
  let stickerFound = false;
  let firstAnswer = true;

  for (const chunk of chunks) {
    const parsed = splitStickerText(chunk);
    stickerFound = stickerFound || parsed.found;
    for (const segment of parsed.segments) {
      if (segment.type === 'text') {
        if (!segment.text) continue;
        out.push({
          type: 'answer',
          id: firstAnswer ? part.id : makeId(),
          text: segment.text,
        });
        firstAnswer = false;
      } else {
        const sticker: StickerPart = { type: 'sticker', id: makeId(), query: segment.query };
        out.push(sticker);
      }
    }
  }

  // No control marker at all: preserve the original part byte-for-byte
  // (including leading/trailing whitespace the user may have sent).
  if (!splitFound && !stickerFound) return [part];
  return out;
}

/** Split every answer part in a message while leaving tool/ask parts in place. */
export function splitAnswerParts(parts: MessagePart[], makeId: () => string): MessagePart[] {
  const out: MessagePart[] = [];
  for (const part of parts) {
    if (part.type !== 'answer') {
      out.push(part);
      continue;
    }
    out.push(...splitAnswerPart(part, makeId));
  }
  return out;
}
