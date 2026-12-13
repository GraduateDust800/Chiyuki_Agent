import { useState, type ReactNode } from 'react';

/**
 * One inline sticker rendered as its own assistant bubble.
 *
 * The model writes ``[Sticker:关键词]`` in chat modes. The WebUI resolves the
 * keyword through the stickers plugin's library and shows the image separately
 * from the text bubble, mirroring QQ's sticker messages. A keyword that no
 * longer matches anything disappears instead of leaving a broken image.
 *
 * ``pinKey`` identifies this particular bubble. The server remembers the
 * sticker it picked the first time and reuses it, so reloading the page no
 * longer shuffles every past sticker into a different image.
 */
export function StickerBubble({
  query,
  pinKey,
}: {
  query: string;
  pinKey?: string;
}): ReactNode {
  const [failed, setFailed] = useState(false);
  if (failed || !query) return null;
  const params = new URLSearchParams({ q: query });
  if (pinKey) params.set('k', pinKey);
  const src = `/api/stickers/inline?${params.toString()}`;
  return (
    <div className="mt-2 w-fit max-w-[240px]">
      <img
        src={src}
        alt={query}
        title={query}
        loading="lazy"
        className="max-h-40 max-w-full rounded-2xl border border-separator/50 bg-surface/60 object-contain shadow-sm"
        onError={() => setFailed(true)}
      />
    </div>
  );
}
