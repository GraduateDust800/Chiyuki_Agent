import type { ReactNode } from 'react';
import { t } from '../../lib/i18n';
import type { ProductItem, QuoteItem } from '../../lib/richblocks';
import { isUploadPath, uploadAttachment, uploadDisplayName } from '../../lib/richblocks';
import { FileCard } from './FileCard';

/**
 * Native renderers for the assistant's ``Quote`` / ``Product`` blocks.
 *
 * Both are declared in the system prompt (see ``src/reply_blocks.py``) and are
 * purely cosmetic: the model quotes the sources it used and the diff stats of
 * the files it touched, the browser turns that into cards.
 */

const QUOTE_ICON = (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
    <path d="M10 7H6a2 2 0 0 0-2 2v3a2 2 0 0 0 2 2h2v1a3 3 0 0 1-3 3" />
    <path d="M20 7h-4a2 2 0 0 0-2 2v3a2 2 0 0 0 2 2h2v1a3 3 0 0 1-3 3" />
  </svg>
);

const PRODUCT_ICON = (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
    <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
    <polyline points="14 2 14 8 20 8" />
    <path d="M9 15l2 2 4-4" />
  </svg>
);

const FILE_ICON = (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
    <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
    <polyline points="14 2 14 8 20 8" />
  </svg>
);

const EXTERNAL_ICON = (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
    <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" />
    <polyline points="15 3 21 3 21 9" />
    <line x1="10" y1="14" x2="21" y2="3" />
  </svg>
);

function BlockShell({
  kind,
  icon,
  title,
  subtitle,
  complete,
  children,
}: {
  kind: 'quote' | 'product';
  icon: ReactNode;
  title: string;
  subtitle?: ReactNode;
  complete: boolean;
  children: ReactNode;
}) {
  return (
    <section className={`rich-block rich-${kind}`}>
      <header className="rich-block-head">
        <span className="rich-block-icon">{icon}</span>
        <span className="rich-block-title">{title}</span>
        {subtitle ? <span className="rich-block-meta">{subtitle}</span> : null}
        {!complete && <span className="rich-stream-dot" title={t('rich_streaming', 'Generating…')} />}
      </header>
      <div className="rich-block-body">{children}</div>
    </section>
  );
}

function hostOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, '');
  } catch {
    return '';
  }
}

function UploadRow({ path }: { path: string }): ReactNode {
  const name = uploadDisplayName(path) || path;
  const att = isUploadPath(path) ? uploadAttachment(path) : null;

  if (!att) {
    return (
      <div className="rich-upload rich-upload-plain" title={path}>
        <span className="rich-upload-icon">{FILE_ICON}</span>
        <span className="rich-upload-text">
          <span className="rich-upload-name">{name}</span>
          <span className="rich-upload-path">{path}</span>
        </span>
      </div>
    );
  }

  if (att.kind === 'image') {
    return (
      <a
        className="rich-upload rich-upload-image"
        href={att.url}
        target="_blank"
        rel="noreferrer"
        download={att.name}
        title={path}
      >
        <img src={att.url} alt={att.name} loading="lazy" />
        <span className="rich-upload-name">{att.name}</span>
      </a>
    );
  }

  return <FileCard att={att} />;
}

export function QuoteBlock({ items, complete }: { items: QuoteItem[]; complete: boolean }): ReactNode {
  const sources = items.filter((item) => item.type === 'search').length;
  const uploads = items.filter((item) => item.type === 'upload').length;
  const parts: string[] = [];
  if (sources) parts.push(t('rich_quote_sources', '{n} sources').replace('{n}', String(sources)));
  if (uploads) parts.push(t('rich_quote_uploads', '{n} uploads').replace('{n}', String(uploads)));

  let index = 0;
  return (
    <BlockShell
      kind="quote"
      icon={QUOTE_ICON}
      title={t('rich_quote_title', 'Sources')}
      subtitle={parts.join(' · ')}
      complete={complete}
    >
      {items.map((item, i) => {
        if (item.type === 'search') {
          index += 1;
          return (
            <a
              key={`s-${i}`}
              className="rich-src"
              href={item.url}
              target="_blank"
              rel="noreferrer"
              title={item.url}
            >
              <span className="rich-src-index">{index}</span>
              <span className="rich-src-title">{item.title}</span>
              <span className="rich-src-host">{hostOf(item.url)}</span>
              <span className="rich-src-arrow">{EXTERNAL_ICON}</span>
            </a>
          );
        }
        if (item.type === 'upload') {
          return <UploadRow key={`u-${i}`} path={item.path} />;
        }
        return (
          <div key={`n-${i}`} className="rich-note">
            {item.text}
          </div>
        );
      })}
    </BlockShell>
  );
}

function splitPath(path: string): { name: string; dir: string } {
  const parts = String(path || '').split(/[\\/]/);
  const name = parts.pop() || path;
  return { name, dir: parts.join('/') };
}

export function ProductBlock({ items, complete }: { items: ProductItem[]; complete: boolean }): ReactNode {
  const added = items.reduce((sum, item) => sum + (item.added || 0), 0);
  const removed = items.reduce((sum, item) => sum + (item.removed || 0), 0);
  const hasDiff = items.some((item) => item.added != null || item.removed != null);

  return (
    <BlockShell
      kind="product"
      icon={PRODUCT_ICON}
      title={t('rich_product_title', 'Changed files')}
      subtitle={
        <>
          <span>{t('rich_product_count', '{n} files').replace('{n}', String(items.length))}</span>
          {hasDiff && (
            <span className="rich-diff-total">
              <span className="rich-diff-add">+{added}</span>
              <span className="rich-diff-del">-{removed}</span>
            </span>
          )}
        </>
      }
      complete={complete}
    >
      {items.map((item, i) => {
        const { name, dir } = splitPath(item.path);
        return (
          <div key={`p-${i}`} className="rich-file" title={item.path}>
            <span className="rich-file-icon">{FILE_ICON}</span>
            <span className="rich-file-main">
              <span className="rich-file-name">{name}</span>
              {dir && <span className="rich-file-dir">· {dir}</span>}
            </span>
            {item.added != null && <span className="rich-diff-add">+{item.added}</span>}
            {item.removed != null && <span className="rich-diff-del">-{item.removed}</span>}
            {item.added == null && item.removed == null && item.meta && (
              <span className="rich-file-meta">{item.meta}</span>
            )}
          </div>
        );
      })}
    </BlockShell>
  );
}
