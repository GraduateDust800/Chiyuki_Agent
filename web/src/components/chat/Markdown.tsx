import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { marked } from 'marked';
import hljs from 'highlight.js';
import DOMPurify from 'dompurify';
import { t } from '../../lib/i18n';
import { parseServedFileUrl } from '../../lib/files';
import { parseRichSegments } from '../../lib/richblocks';
import type { RichSegment } from '../../lib/richblocks';
import { buildFileCardElement } from './FileCard';
import { ProductBlock, QuoteBlock } from './RichBlocks';
import { useTypewriter } from '../../hooks/useTypewriter';
import { ImageLightbox } from './ImageLightbox';

marked.setOptions({ breaks: true, gfm: true });

export function renderMarkdown(md: string): string {
  const raw = marked.parse(md || '', { async: false }) as string;
  return DOMPurify.sanitize(raw, { ADD_ATTR: ['target'] });
}

const COPY_ICON =
  '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1"/></svg>';
const CHECK_ICON =
  '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"/></svg>';

function upgradeFileCards(container: HTMLElement) {
  container.querySelectorAll('a[href]').forEach((anchor) => {
    if (anchor.closest('.file-card')) return;
    const info = parseServedFileUrl(anchor.getAttribute('href') || undefined);
    if (!info) return;
    const card = buildFileCardElement(info);
    const parent = anchor.parentElement;
    if (parent && parent.tagName === 'P' && parent.childNodes.length === 1) {
      parent.replaceWith(card);
    } else {
      anchor.replaceWith(card);
    }
  });
}

function addHtmlPreview(wrapper: HTMLElement, pre: HTMLElement) {
  if (wrapper.dataset.htmlPreviewAdded) return;
  wrapper.dataset.htmlPreviewAdded = '1';
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'code-preview-btn';
  btn.title = t('code_preview_html', '在沙盒中预览这段 HTML');
  btn.textContent = t('code_preview', '预览');
  let panel: HTMLElement | null = null;
  btn.addEventListener('click', (event) => {
    event.stopPropagation();
    if (panel) {
      panel.remove();
      panel = null;
      btn.classList.remove('active');
      return;
    }
    const code = pre.querySelector('code');
    const frame = document.createElement('iframe');
    frame.className = 'html-preview-frame';
    // No ``allow-same-origin``: the document gets an opaque origin, so it can
    // run its own scripts but never touch the WebUI's cookies or DOM.
    frame.setAttribute('sandbox', 'allow-scripts allow-forms allow-popups allow-modals allow-downloads');
    frame.setAttribute('referrerpolicy', 'no-referrer');
    frame.srcdoc = code ? code.textContent || '' : pre.textContent || '';
    panel = document.createElement('div');
    panel.className = 'html-preview-panel';
    panel.appendChild(frame);
    wrapper.after(panel);
    btn.classList.add('active');
  });
  wrapper.appendChild(btn);
}

function decorateCode(container: HTMLElement) {
  container.querySelectorAll('pre code').forEach((block) => {
    const el = block as HTMLElement;
    if (!el.dataset.highlighted) {
      hljs.highlightElement(el);
      el.dataset.highlighted = '1';
    }
  });
  container.querySelectorAll('pre').forEach((pre) => {
    const el = pre as HTMLElement;
    if (el.dataset.copyBtnAdded) return;
    el.dataset.copyBtnAdded = '1';
    const wrapper = document.createElement('div');
    wrapper.className = 'code-block-wrapper';
    el.parentNode?.insertBefore(wrapper, el);
    wrapper.appendChild(el);
    const code = el.querySelector('code');
    if (code && /(?:^|\s)language-html?(?:\s|$)/i.test(code.className)) {
      addHtmlPreview(wrapper, el);
    }
    const btn = document.createElement('button');
    btn.className = 'copy-code-btn';
    btn.title = t('copy_code', 'Copy code');
    btn.innerHTML = COPY_ICON;
    btn.addEventListener('click', async (e) => {
      e.stopPropagation();
      const code = el.querySelector('code');
      const text = code ? code.textContent || '' : el.textContent || '';
      try {
        await navigator.clipboard.writeText(text);
      } catch {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        document.body.removeChild(ta);
      }
      btn.classList.add('copied');
      btn.innerHTML = CHECK_ICON;
      setTimeout(() => {
        btn.classList.remove('copied');
        btn.innerHTML = COPY_ICON;
      }, 2000);
    });
    wrapper.appendChild(btn);
  });
}

/** One Markdown chunk: sanitised HTML plus the DOM decorations it owns. */
function MarkdownChunk({
  html,
  cursor = false,
  onImageClick,
}: {
  html: string;
  cursor?: boolean;
  onImageClick?: (src: string, alt: string) => void;
}): ReactNode {
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    upgradeFileCards(el);
    decorateCode(el);

    // Make images clickable for lightbox preview
    if (onImageClick) {
      el.querySelectorAll('img').forEach((img) => {
        const image = img as HTMLElement;
        if (image.dataset.lightboxBound) return;
        image.dataset.lightboxBound = '1';
        image.style.cursor = 'zoom-in';
        image.addEventListener('click', () => {
          onImageClick(image.getAttribute('src') || '', image.getAttribute('alt') || '');
        });
      });
    }

    el.querySelectorAll('.stream-cursor').forEach((node) => node.remove());
    if (cursor) {
      const caret = document.createElement('span');
      caret.className = 'stream-cursor';
      const last = el.lastElementChild;
      if (last && /^(P|LI|H1|H2|H3|H4|H5|H6|BLOCKQUOTE|TD|DD)$/.test(last.tagName)) {
        last.appendChild(caret);
      } else if (last) {
        last.insertAdjacentElement('afterend', caret);
      } else {
        el.appendChild(caret);
      }
    }
  }, [html, cursor, onImageClick]);

  return <div ref={ref} className="md-chunk" dangerouslySetInnerHTML={{ __html: html }} />;
}

type RenderedSegment =
  | { type: 'markdown'; html: string }
  | { type: 'quote'; items: Extract<RichSegment, { type: 'quote' }>['items']; complete: boolean }
  | { type: 'product'; items: Extract<RichSegment, { type: 'product' }>['items']; complete: boolean };

export function Markdown({
  text,
  streaming = false,
  cursor,
  className,
  rich = false,
}: {
  text: string;
  streaming?: boolean;
  cursor?: boolean;
  className?: string;
  /** Render the assistant's ```Quote / ```Product blocks as cards. */
  rich?: boolean;
}): ReactNode {
  const { displayed, typing } = useTypewriter(text, streaming);
  // ``streaming`` describes the model, ``typing`` the animation: the message is
  // still "live" until every character has been revealed, even if the turn has
  // already been marked complete.
  const live = streaming || typing;
  const showCursor = !!cursor && live;
  const [lightbox, setLightbox] = useState<{ src: string; alt: string } | null>(null);

  const segments = useMemo<RenderedSegment[]>(() => {
    const parsed = rich
      ? parseRichSegments(displayed, live)
      : [{ type: 'markdown' as const, text: displayed }];
    return parsed.map((segment): RenderedSegment => {
      if (segment.type === 'markdown') return { type: 'markdown', html: renderMarkdown(segment.text) };
      // A finished reply never keeps the "still arriving" dot, even if the
      // model forgot the closing fence.
      const complete = segment.complete || !live;
      if (segment.type === 'quote') {
        return { type: 'quote', items: segment.items, complete };
      }
      return { type: 'product', items: segment.items, complete };
    });
  }, [displayed, rich, live]);

  const lastIndex = segments.length - 1;
  const handleImageClick = useCallback((src: string, alt: string) => {
    setLightbox({ src, alt });
  }, []);

  return (
    <>
      <div className={`markdown-body ${className || ''}`}>
        {segments.map((segment, index) => {
          if (segment.type === 'markdown') {
            return (
              <MarkdownChunk
                key={index}
                html={segment.html}
                cursor={showCursor && index === lastIndex}
                onImageClick={handleImageClick}
              />
            );
          }
          if (segment.type === 'quote') {
            return <QuoteBlock key={index} items={segment.items} complete={segment.complete} />;
          }
          return <ProductBlock key={index} items={segment.items} complete={segment.complete} />;
        })}
        {showCursor && (lastIndex < 0 || segments[lastIndex].type !== 'markdown') && (
          <span className="stream-cursor" />
        )}
      </div>
      <ImageLightbox
        open={!!lightbox}
        src={lightbox?.src || ''}
        alt={lightbox?.alt || ''}
        onClose={() => setLightbox(null)}
      />
    </>
  );
}
