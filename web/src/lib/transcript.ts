import type { ChatMessage } from '../types';
import { t } from './i18n';
import { richSegmentsToText } from './richblocks';

export type TranscriptFormat = 'markdown' | 'text' | 'json';

export interface TranscriptEntry {
  role: 'user' | 'assistant';
  text: string;
  attachments?: string[];
}

/** Turn one rendered bubble into a plain transcript entry. */
export function transcriptEntryOf(message: ChatMessage): TranscriptEntry | null {
  if (message.kind === 'user') {
    const attachments = message.attachments.map((att) => att.name).filter(Boolean);
    const text = (message.text || '').trim();
    if (!text && !attachments.length) return null;
    return { role: 'user', text, attachments: attachments.length ? attachments : undefined };
  }
  if (message.kind === 'assistant') {
    const raw = message.parts
      .map((part) => (part.type === 'answer' ? part.text : ''))
      .filter(Boolean)
      .join('\n\n')
      .trim();
    const text = richSegmentsToText(raw);
    const attachments = (message.attachments || []).map((att) => att.name).filter(Boolean);
    if (!text && !attachments.length) return null;
    return { role: 'assistant', text, attachments: attachments.length ? attachments : undefined };
  }
  return null;
}

/**
 * Collect the selected bubbles in display order. Passing no ``ids`` exports
 * the whole conversation.
 */
export function collectTranscript(messages: ChatMessage[], ids?: Set<string> | null): TranscriptEntry[] {
  const out: TranscriptEntry[] = [];
  for (const message of messages) {
    if (ids && !ids.has(message.id)) continue;
    const entry = transcriptEntryOf(message);
    if (entry) out.push(entry);
  }
  return out;
}

function roleLabel(role: TranscriptEntry['role']): string {
  return role === 'user' ? t('transcript_user', 'User') : t('transcript_assistant', 'Assistant');
}

export function buildTranscript(
  entries: TranscriptEntry[],
  format: TranscriptFormat,
  title = t('transcript_title', 'Conversation'),
): string {
  if (format === 'json') {
    return JSON.stringify(
      {
        title,
        exported_at: new Date().toISOString(),
        messages: entries,
      },
      null,
      2,
    );
  }

  if (format === 'text') {
    const chunks: string[] = [];
    entries.forEach((entry) => {
      const lines = [`${roleLabel(entry.role)}:`, entry.text];
      if (entry.attachments?.length) {
        lines.push(`${t('transcript_attachments', 'Attachments')}: ${entry.attachments.join(', ')}`);
      }
      chunks.push(lines.join('\n'));
    });
    return chunks.join('\n\n');
  }

  const chunks: string[] = [`# ${title}`];
  entries.forEach((entry) => {
    chunks.push(`## ${roleLabel(entry.role)}`);
    chunks.push(entry.text);
    if (entry.attachments?.length) {
      chunks.push(`> ${t('transcript_attachments', 'Attachments')}: ${entry.attachments.join(', ')}`);
    }
  });
  return chunks.join('\n\n');
}

/** ``20261209-173455`` — stable, sortable and safe in a filename. */
export function fileStamp(date = new Date()): string {
  const pad = (value: number) => String(value).padStart(2, '0');
  return (
    `${date.getFullYear()}${pad(date.getMonth() + 1)}${pad(date.getDate())}` +
    `-${pad(date.getHours())}${pad(date.getMinutes())}${pad(date.getSeconds())}`
  );
}

export function transcriptFilename(format: TranscriptFormat, prefix = 'chiyuki-conversation'): string {
  const ext = format === 'json' ? 'json' : format === 'text' ? 'txt' : 'md';
  return `${prefix}-${fileStamp()}.${ext}`;
}

export function downloadText(filename: string, content: string, mime = 'text/plain;charset=utf-8'): void {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export function writeTranscriptFile(
  entries: TranscriptEntry[],
  format: TranscriptFormat,
  title?: string,
): void {
  const content = buildTranscript(entries, format, title);
  const mime =
    format === 'json'
      ? 'application/json;charset=utf-8'
      : format === 'text'
        ? 'text/plain;charset=utf-8'
        : 'text/markdown;charset=utf-8';
  downloadText(transcriptFilename(format), content, mime);
}
