import type { AttachmentRecord, MessagePart } from '../types';

/** Tools whose result carries files the WebUI renders itself. */
const FILE_TOOLS = new Set(['send_file']);

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function parseOutput(raw?: string): Record<string, unknown> | null {
  if (!raw) return null;
  const text = raw.trim();
  if (!text.startsWith('{')) return null;
  try {
    return asRecord(JSON.parse(text));
  } catch {
    return null;
  }
}

/**
 * File records carried by a `send_file` tool payload.
 *
 * The backend answers with `{success, message, files: [{name, url, size,
 * mime, kind}]}` instead of a Markdown link, so the UI can render the files
 * itself. Anything else (older builds, QQ-shaped results) yields `[]`.
 */
export function attachmentsFromPayload(data: unknown): AttachmentRecord[] {
  const payload = asRecord(data);
  const files = payload && Array.isArray(payload.files) ? (payload.files as unknown[]) : [];
  const out: AttachmentRecord[] = [];
  const seen = new Set<string>();
  for (const raw of files) {
    const item = asRecord(raw);
    const url = typeof item?.url === 'string' ? item.url : '';
    if (!url || seen.has(url)) continue;
    seen.add(url);
    out.push({
      name: typeof item?.name === 'string' && item.name ? item.name : 'file',
      url,
      size: typeof item?.size === 'number' ? item.size : null,
      mime: typeof item?.mime === 'string' ? item.mime : '',
      kind: item?.kind === 'image' ? 'image' : 'file',
    });
  }
  return out;
}

/**
 * Files a completed turn delivered, in send order. Used by the assistant
 * bubble to append cards on its own.
 */
export function attachmentsFromParts(parts: MessagePart[]): AttachmentRecord[] {
  const out: AttachmentRecord[] = [];
  const seen = new Set<string>();
  for (const part of parts) {
    if (part.type !== 'tool' || part.status !== 'done') continue;
    const payload = parseOutput(part.output);
    // ``send_file`` always carries files; any other tool may carry files
    // downloaded from a remote plugin host (``remote_artifacts``).
    const remote = payload?.remote_artifacts === true;
    if (!FILE_TOOLS.has(part.name) && !remote) continue;
    for (const att of attachmentsFromPayload(payload)) {
      const key = att.url || `${att.name}:${att.size ?? ''}`;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(att);
    }
  }
  return out;
}

/** Merge attachment lists, dropping duplicates by URL (or name when offline). */
export function mergeAttachments(
  ...groups: (AttachmentRecord[] | undefined | null)[]
): AttachmentRecord[] {
  const out: AttachmentRecord[] = [];
  const seen = new Set<string>();
  for (const group of groups) {
    for (const att of group || []) {
      if (!att) continue;
      const key = att.url || `${att.name}:${att.size ?? ''}`;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(att);
    }
  }
  return out;
}
