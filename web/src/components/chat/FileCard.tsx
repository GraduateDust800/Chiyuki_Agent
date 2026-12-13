import type { ReactNode } from 'react';
import type { AttachmentRecord } from '../../types';
import { fileExt, fileKind, formatBytes } from '../../lib/files';
import { t } from '../../lib/i18n';

function Icon({ kind }: { kind: string }): ReactNode {
  if (kind === 'image') {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
        <rect x="3" y="3" width="18" height="18" rx="2" />
        <circle cx="8.5" cy="8.5" r="1.5" />
        <polyline points="21 15 16 10 5 21" />
      </svg>
    );
  }
  if (kind === 'code') {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
        <polyline points="16 18 22 12 16 6" />
        <polyline points="8 6 2 12 8 18" />
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
      <polyline points="14 2 14 8 20 8" />
      <line x1="8" y1="13" x2="16" y2="13" />
      <line x1="8" y1="17" x2="16" y2="17" />
    </svg>
  );
}

const DOWNLOAD_ICON =
  '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>';

export function FileCard({
  att,
  progress,
  onRemove,
}: {
  att: AttachmentRecord;
  progress?: number;
  onRemove?: () => void;
}) {
  const name = att.name || 'file';
  const ext = fileExt(name) || 'FILE';
  const kind = fileKind(ext, att.kind);
  const sizeText = att.size != null ? formatBytes(att.size) : '';
  return (
    <div className="file-card">
      <div className={`file-card-icon kind-${kind}`}>
        <Icon kind={kind} />
      </div>
      <div className="file-card-info">
        <div className="file-card-name" title={name}>
          {name}
        </div>
        <div className="file-card-meta">{sizeText ? `${ext} ${sizeText}` : ext}</div>
        {progress != null && (
          <div className="mt-1 h-1 w-full overflow-hidden rounded-full bg-default">
            <div
              className="h-full rounded-full bg-accent transition-all"
              style={{ width: `${Math.max(0, Math.min(100, Math.round(progress * 100)))}%` }}
            />
          </div>
        )}
      </div>
      {att.url && (
        <a className="file-card-download" href={att.url} download={name} title={t('file_download', 'Download')}>
          <span dangerouslySetInnerHTML={{ __html: DOWNLOAD_ICON }} />
        </a>
      )}
      {onRemove && (
        <button type="button" className="file-card-remove" title={t('file_remove', 'Remove')} onClick={onRemove}>
          &times;
        </button>
      )}
    </div>
  );
}

export function buildFileCardElement(att: AttachmentRecord): HTMLElement {
  const name = att.name || 'file';
  const ext = fileExt(name) || 'FILE';
  const kind = fileKind(ext, att.kind);
  const sizeText = att.size != null ? formatBytes(att.size) : '';

  const card = document.createElement('div');
  card.className = 'file-card';

  const icon = document.createElement('div');
  icon.className = `file-card-icon kind-${kind}`;
  icon.innerHTML =
    kind === 'image'
      ? '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/></svg>'
      : kind === 'code'
        ? '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>'
        : '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="16" y2="17"/></svg>';

  const info = document.createElement('div');
  info.className = 'file-card-info';
  const nameEl = document.createElement('div');
  nameEl.className = 'file-card-name';
  nameEl.textContent = name;
  nameEl.title = name;
  const metaEl = document.createElement('div');
  metaEl.className = 'file-card-meta';
  metaEl.textContent = sizeText ? `${ext} ${sizeText}` : ext;
  info.appendChild(nameEl);
  info.appendChild(metaEl);

  card.appendChild(icon);
  card.appendChild(info);

  if (att.url) {
    const dl = document.createElement('a');
    dl.className = 'file-card-download';
    dl.href = att.url;
    dl.setAttribute('download', name);
    dl.title = t('file_download', 'Download');
    dl.innerHTML = DOWNLOAD_ICON;
    card.appendChild(dl);
  }
  return card;
}
