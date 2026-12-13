import type { ReactNode } from 'react';
import { t } from '../../../lib/i18n';
import { formatBytes, isRecord, numOf, Pill, text, type ToolViewProps } from './shared';

/** ``view_image`` returns metadata + either a vision description or a note. */
export function ImageInspectView({ data }: ToolViewProps): ReactNode {
  if (!isRecord(data)) return null;
  const path = text(data.path);
  if (!path) return null;
  const name = text(data.name) || path.split(/[\\/]/).pop() || path;
  const width = numOf(data.width);
  const height = numOf(data.height);
  const size = numOf(data.size_bytes);
  const mime = text(data.mime);
  const note = text(data.note);
  const description = text(data.description);
  const native = data.model_visible === true;

  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
        <span className="min-w-0 truncate font-medium text-foreground/85" title={path}>{name}</span>
        {width != null && height != null && <Pill tone="accent">{width}×{height}</Pill>}
        {size != null && <Pill>{formatBytes(size)}</Pill>}
        {mime && <Pill>{mime}</Pill>}
        {native && <Pill tone="success">{t('tool_image_attached', '已附加给模型')}</Pill>}
        <span className="ml-auto shrink-0 font-mono text-[10px] text-muted/60" title={path}>
          {path}
        </span>
      </div>
      {note && (
        <div className="text-[11px] text-muted">
          {t('tool_image_note', '关注点')}：{note}
        </div>
      )}
      {description && (
        <div className="whitespace-pre-wrap break-words rounded-lg border border-separator/60 bg-default/40 px-2.5 py-2 text-[11px] leading-[1.65] text-foreground/80">
          {description}
        </div>
      )}
    </div>
  );
}
