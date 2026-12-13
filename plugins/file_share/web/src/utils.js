export const CATEGORIES = [
  { key: 'all', label: '全部', icon: 'folder' },
  { key: 'image', label: '图片', icon: 'image' },
  { key: 'document', label: '文档', icon: 'document' },
  { key: 'archive', label: '压缩包', icon: 'archive' },
  { key: 'media', label: '音视频', icon: 'media' },
  { key: 'code', label: '代码', icon: 'code' },
  { key: 'other', label: '其他', icon: 'file' },
];

const EXT_GROUPS = {
  image: new Set([
    'jpg', 'jpeg', 'png', 'gif', 'webp', 'bmp', 'svg', 'ico', 'avif',
    'heic', 'heif', 'tif', 'tiff', 'apng',
  ]),
  document: new Set([
    'pdf', 'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx', 'txt', 'md',
    'markdown', 'csv', 'tsv', 'rtf', 'odt', 'ods', 'odp', 'epub', 'log',
  ]),
  archive: new Set(['zip', 'rar', '7z', 'tar', 'gz', 'tgz', 'bz2', 'xz', 'zst', 'jar', 'iso']),
  media: new Set([
    'mp4', 'webm', 'mkv', 'mov', 'avi', 'flv', 'm4v', 'mp3', 'wav',
    'flac', 'ogg', 'm4a', 'aac', 'opus', 'wma', 'mid', 'midi',
  ]),
  code: new Set([
    'py', 'js', 'mjs', 'cjs', 'ts', 'tsx', 'jsx', 'vue', 'json', 'yaml',
    'yml', 'toml', 'xml', 'html', 'htm', 'css', 'scss', 'sass', 'less',
    'sh', 'bash', 'zsh', 'fish', 'c', 'h', 'cpp', 'hpp', 'cc', 'java',
    'go', 'rs', 'rb', 'php', 'sql', 'lua', 'r', 'swift', 'kt', 'ipynb',
  ]),
};

const PREVIEW_TEXT = new Set([
  'txt', 'md', 'markdown', 'log', 'csv', 'tsv', 'json', 'yaml', 'yml',
  'toml', 'ini', 'conf', 'cfg', 'xml', 'html', 'htm', 'css', 'scss',
  'less', 'js', 'mjs', 'cjs', 'ts', 'tsx', 'jsx', 'vue', 'py', 'sh',
  'bash', 'zsh', 'fish', 'c', 'h', 'cpp', 'hpp', 'cc', 'java', 'go',
  'rs', 'rb', 'php', 'sql', 'lua', 'r', 'swift', 'kt', 'ipynb', 'env',
]);
const PREVIEW_VIDEO = new Set(['mp4', 'webm', 'mov', 'm4v', 'ogv']);
const PREVIEW_AUDIO = new Set(['mp3', 'wav', 'flac', 'ogg', 'm4a', 'aac', 'opus', 'wma']);

/** Which preview renderer the dialog should use (``none`` = download only). */
export function previewKind(file) {
  if (file?.kind === 'image') return 'image';
  const ext = extOf(file);
  if (PREVIEW_VIDEO.has(ext)) return 'video';
  if (PREVIEW_AUDIO.has(ext)) return 'audio';
  if (ext === 'pdf') return 'pdf';
  if (PREVIEW_TEXT.has(ext)) return 'text';
  return 'none';
}

export function extOf(file) {
  const source = String(file?.ext || file?.name || '');
  if (source.startsWith('.')) return source.slice(1).toLowerCase();
  const idx = source.lastIndexOf('.');
  return idx > 0 ? source.slice(idx + 1).toLowerCase() : '';
}

export function classify(file) {
  const ext = extOf(file);
  for (const [key, set] of Object.entries(EXT_GROUPS)) {
    if (set.has(ext)) return key;
  }
  return 'other';
}

export function formatBytes(bytes) {
  const value = Number(bytes);
  if (!Number.isFinite(value) || value <= 0) return '0 B';
  if (value < 1024) return `${Math.round(value)} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  let size = value / 1024;
  let index = 0;
  while (size >= 1024 && index < units.length - 1) {
    size /= 1024;
    index += 1;
  }
  const digits = size >= 100 ? 0 : size >= 10 ? 1 : 2;
  return `${size.toFixed(digits)} ${units[index]}`;
}

export function formatCount(value) {
  const number = Number(value) || 0;
  return number.toLocaleString('zh-CN');
}

export function formatRelative(timestamp) {
  const time = Number(timestamp) * 1000;
  if (!Number.isFinite(time) || time <= 0) return '未知时间';
  const diff = Date.now() - time;
  if (diff < 60_000) return '刚刚';
  if (diff < 3_600_000) return `${Math.floor(diff / 60_000)} 分钟前`;
  if (diff < 86_400_000) return `${Math.floor(diff / 3_600_000)} 小时前`;
  if (diff < 7 * 86_400_000) return `${Math.floor(diff / 86_400_000)} 天前`;
  return formatDate(timestamp);
}

export function formatDate(timestamp) {
  const date = new Date(Number(timestamp) * 1000);
  if (Number.isNaN(date.getTime())) return '未知';
  const now = new Date();
  const sameYear = date.getFullYear() === now.getFullYear();
  const month = date.getMonth() + 1;
  const day = date.getDate();
  return sameYear ? `${month} 月 ${day} 日` : `${date.getFullYear()} 年 ${month} 月 ${day} 日`;
}

export function formatDateTime(timestamp) {
  const date = new Date(Number(timestamp) * 1000);
  if (Number.isNaN(date.getTime())) return '';
  const pad = (value) => String(value).padStart(2, '0');
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ` +
    `${pad(date.getHours())}:${pad(date.getMinutes())}`
  );
}

export function absoluteUrl(url) {
  try {
    return new URL(url, window.location.origin).href;
  } catch {
    return url;
  }
}
