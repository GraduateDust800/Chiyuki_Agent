import { useState, type ReactNode } from 'react';
import { t } from '../../../lib/i18n';
import { isRecord, numOf, Pill, recordsOf, text, type ToolViewProps } from './shared';

/** ``list_image_models`` returns ``{total, matched, shown, models[]}``. */
export function ImageModelsView({ data }: ToolViewProps): ReactNode {
  const [limit, setLimit] = useState(20);
  if (!isRecord(data)) return null;
  const models = recordsOf(data.models);
  if (!models.length) return null;
  const total = numOf(data.total);
  const shown = models.slice(0, limit);

  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
        <Pill tone="accent">
          {t('tool_image_models_matched', '匹配 {n} 个').replace('{n}', String(numOf(data.matched) ?? models.length))}
        </Pill>
        {total != null && (
          <span>{t('tool_image_models_total', '接口共 {n} 个').replace('{n}', String(total))}</span>
        )}
      </div>
      <div className="divide-y divide-separator/40 overflow-hidden rounded-lg border border-separator/50 bg-default/40">
        {shown.map((model, index) => {
          const id = text(model.id) || text(model.name);
          const status = text(model.status);
          const domain = text(model.domain);
          return (
            <div key={`${id}-${index}`} className="flex items-center gap-2 px-2 py-1 text-[11px]">
              <span className="min-w-0 flex-1 truncate font-mono" title={id}>{id}</span>
              {domain && <Pill>{domain}</Pill>}
              {status && (
                <Pill tone={/active|online|ok/i.test(status) ? 'success' : 'muted'}>{status}</Pill>
              )}
            </div>
          );
        })}
      </div>
      {models.length > shown.length && (
        <button
          type="button"
          onClick={() => setLimit((value) => value + 40)}
          className="w-full rounded-lg px-2 py-1 text-[11px] font-medium text-accent transition hover:bg-accent/10"
        >
          {t('tool_show_more', '显示其余 {n} 项').replace('{n}', String(models.length - shown.length))}
        </button>
      )}
    </div>
  );
}
