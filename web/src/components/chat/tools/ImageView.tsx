import { useMemo, useState, type ReactNode } from 'react';
import { t } from '../../../lib/i18n';
import { isRecord, Pill, recordsOf, text, type ToolViewProps } from './shared';
import { ImageLightbox } from '../ImageLightbox';

const IMAGE_RE = /!\[[^\]]*\]\(([^)\s]+)\)/g;
const BARE_RE = /https?:\/\/[^\s"'<>)]+\.(?:png|jpe?g|gif|webp|avif|bmp)(?:\?[^\s"'<>)]*)?/gi;

/** Whether this payload actually carries images worth rendering. */
export function hasImages(data: unknown, raw: string): boolean {
  if (isRecord(data)) {
    if (recordsOf(data.images).length > 0) return true;
    if (text(data.url) || text(data.image_url) || text(data.output_url)) return true;
  }
  IMAGE_RE.lastIndex = 0;
  BARE_RE.lastIndex = 0;
  return IMAGE_RE.test(raw) || BARE_RE.test(raw);
}

interface Pic {
  src: string;
  full: string;
  title?: string;
  meta?: string;
  page?: string;
}

function extractMarkdownImages(raw: string): Pic[] {
  const seen = new Set<string>();
  const pics: Pic[] = [];
  for (const match of raw.matchAll(IMAGE_RE)) {
    const url = match[1];
    if (!url || seen.has(url)) continue;
    seen.add(url);
    pics.push({ src: url, full: url });
  }
  if (!pics.length) {
    for (const match of raw.matchAll(BARE_RE)) {
      const url = match[0];
      if (seen.has(url)) continue;
      seen.add(url);
      pics.push({ src: url, full: url });
    }
  }
  return pics;
}

function stripUrls(raw: string): string {
  return raw
    .replace(IMAGE_RE, '')
    .replace(BARE_RE, '')
    .replace(/\n{3,}/g, '\n\n')
    .trim()
    .slice(0, 1200);
}

function PicGrid({ pics }: { pics: Pic[] }): ReactNode {
  const [limit, setLimit] = useState(9);
  const [broken, setBroken] = useState<Record<number, boolean>>({});
  const [lightbox, setLightbox] = useState<{ src: string; alt?: string } | null>(null);
  const shown = pics.slice(0, limit);

  return (
    <>
      <div className="flex flex-col gap-1.5">
        <div className="grid grid-cols-3 gap-1.5">
          {shown.map((pic, index) => (
            <div
              key={`${pic.full}-${index}`}
              className="group relative overflow-hidden rounded-lg border border-separator/60 bg-default"
            >
              <button
                type="button"
                className="block w-full appearance-none border-0 bg-transparent p-0"
                onClick={() => setLightbox({ src: pic.full, alt: pic.title })}
                title={pic.title || pic.full}
              >
                {broken[index] ? (
                  <div className="flex aspect-square items-center justify-center px-1 text-center text-[10px] text-muted">
                    {t('image_load_failed', '加载失败')}
                  </div>
                ) : (
                  <img
                    src={pic.src}
                    alt={pic.title || ''}
                    loading="lazy"
                    referrerPolicy="no-referrer"
                    className="aspect-square w-full object-cover transition duration-200 group-hover:scale-[1.03]"
                    onError={() => setBroken((prev) => ({ ...prev, [index]: true }))}
                  />
                )}
              </button>
              {pic.title && (
                <div className="pointer-events-none absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/70 to-transparent px-1.5 py-1">
                  <div className="truncate text-[10px] text-white/90">{pic.title}</div>
                </div>
              )}
            </div>
          ))}
        </div>
        <div className="flex items-center justify-between gap-2 text-[11px] text-muted">
          <span>{t('image_count', '{n} 张图片').replace('{n}', String(pics.length))}</span>
          {pics.length > shown.length && (
            <button
              type="button"
              onClick={() => setLimit((v) => v + 9)}
              className="rounded-lg px-1.5 py-0.5 font-medium text-accent transition hover:bg-accent/10"
            >
              {t('tool_show_more', 'Show {n} more').replace('{n}', String(pics.length - shown.length))}
            </button>
          )}
        </div>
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

export function ImageView({ data, raw, tool }: ToolViewProps): ReactNode {
  const pics = useMemo<Pic[]>(() => {
    if (isRecord(data)) {
      const images = recordsOf(data.images);
      if (images.length) {
        return images
          .map((item) => {
            const full = text(item.image_url) || text(item.url) || text(item.local_path);
            const src = text(item.thumbnail_url) || full;
            const metaParts = [
              text(item.width) && text(item.height) ? `${text(item.width)}×${text(item.height)}` : '',
              text(item.size_human),
              text(item.source),
            ].filter(Boolean);
            return {
              src,
              full,
              title: text(item.title) || undefined,
              meta: metaParts.join(' · '),
              page: text(item.page_url) || undefined,
            };
          })
          .filter((pic) => !!pic.src);
      }
      const single = text(data.url) || text(data.image_url) || text(data.output_url);
      if (single) return [{ src: text(data.thumbnail_url) || single, full: single }];
    }
    return extractMarkdownImages(raw);
  }, [data, raw]);

  if (!pics.length) return null;

  const caption = isRecord(data) && text(data.query) ? text(data.query) : '';
  const note = stripUrls(raw);
  const prompt = isRecord(tool.args) ? text(tool.args.prompt) : '';

  return (
    <div className="flex flex-col gap-1.5">
      {(caption || prompt) && (
        <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
          <Pill tone="accent">{caption || prompt.slice(0, 80)}</Pill>
        </div>
      )}
      <PicGrid pics={pics} />
      {!isRecord(data) && note && (
        <div className="whitespace-pre-wrap break-words text-[11px] text-muted">{note}</div>
      )}
    </div>
  );
}
