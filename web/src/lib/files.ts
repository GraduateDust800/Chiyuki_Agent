import type { AttachmentRecord } from '../types';

export function formatBytes(bytes?: number | null): string {
  const n = Number(bytes);
  if (!isFinite(n) || n < 0) return '';
  if (n < 1024) return n + ' Bytes';
  const units = ['KB', 'MB', 'GB', 'TB'];
  let value = n / 1024;
  let i = 0;
  while (value >= 1024 && i < units.length - 1) {
    value /= 1024;
    i++;
  }
  return value.toFixed(2) + ' ' + units[i];
}

export function stripFileContents(text?: string): string {
  if (!text) return '';
  return String(text).replace(/<file_contents>[\s\S]*?<\/file_contents>/gi, '').trim();
}

export function fileExt(name?: string): string {
  const base = String(name || '').split(/[\\/]/).pop() || '';
  const dot = base.lastIndexOf('.');
  if (dot <= 0 || dot === base.length - 1) return '';
  return base.slice(dot + 1).toUpperCase();
}

const CODE_EXT = [
  'PY', 'JS', 'TS', 'TSX', 'JSX', 'VUE', 'GO', 'RS', 'RB', 'PHP',
  'JAVA', 'C', 'H', 'CPP', 'HPP', 'CS', 'LUA', 'SH', 'BASH', 'ZSH', 'SQL',
  'JSON', 'YAML', 'YML', 'TOML', 'XML', 'HTML', 'CSS', 'SCSS',
];

export type FileKind = 'doc' | 'code' | 'image';

export function fileKind(ext: string, kind?: string): FileKind {
  if (kind === 'image') return 'image';
  if (CODE_EXT.indexOf(ext) !== -1) return 'code';
  return 'doc';
}

export function attachmentOf(file: File): AttachmentRecord {
  const mime = file.type || '';
  return {
    name: file.name,
    size: file.size,
    mime,
    kind: mime.indexOf('image/') === 0 ? 'image' : 'file',
  };
}

export function parseServedFileUrl(href?: string): AttachmentRecord | null {
  if (!href) return null;
  let url: URL;
  try {
    url = new URL(href, window.location.href);
  } catch {
    return null;
  }
  if (url.searchParams.get('dfile') !== '1') return null;
  const parts = url.pathname.split('/');
  const last = decodeURIComponent(parts[parts.length - 1] || '');
  const name = url.searchParams.get('name') || last || 'file';
  const rawSize = parseInt(url.searchParams.get('size') || '', 10);
  const mime = url.searchParams.get('mime') || '';
  return {
    name,
    size: isNaN(rawSize) ? null : rawSize,
    mime,
    url: href,
    kind: mime.indexOf('image/') === 0 ? 'image' : 'file',
  };
}

export function abbreviateHome(path: string, home?: string | null): string {
  if (home && path.indexOf(home) === 0) {
    return '~' + path.slice(home.length);
  }
  return path;
}

export function escapeHtml(str: string): string {
  const div = document.createElement('div');
  div.textContent = str;
  return div.innerHTML;
}

export function parseTags(text: string): string[] {
  return String(text || '')
    .split(/[,，]/)
    .map((s) => s.trim())
    .filter(Boolean);
}
