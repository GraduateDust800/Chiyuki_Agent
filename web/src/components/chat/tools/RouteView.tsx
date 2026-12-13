import { useState, type ReactNode } from 'react';
import { t } from '../../../lib/i18n';
import {
  formatDistance,
  formatDuration,
  isRecord,
  numOf,
  Pill,
  recordsOf,
  text,
  ToolSection,
  type ToolViewProps,
} from './shared';

function StepList({
  steps,
  tone = 'muted',
}: {
  steps: Record<string, unknown>[];
  tone?: 'muted' | 'accent';
}): ReactNode {
  if (!steps.length) return null;
  return (
    <ol className="relative flex flex-col gap-0">
      {steps.map((step, index) => {
        const distance = formatDistance(numOf(step.distance));
        const duration = formatDuration(numOf(step.duration));
        const isLast = index === steps.length - 1;
        return (
          <li key={index} className="relative flex gap-2.5 pb-2 last:pb-0">
            {!isLast && (
              <span className="absolute left-[9px] top-4 h-[calc(100%-10px)] w-px bg-separator" aria-hidden />
            )}
            <span
              className={`relative z-10 mt-0.5 flex h-[19px] w-[19px] shrink-0 items-center justify-center rounded-full text-[10px] font-semibold tabular-nums ${
                tone === 'accent' ? 'bg-accent/15 text-accent' : 'bg-default text-muted'
              }`}
            >
              {index + 1}
            </span>
            <div className="min-w-0 flex-1">
              <div className="break-words text-xs leading-5">{text(step.instruction) || '—'}</div>
              {(distance !== '—' || duration !== '—') && (
                <div className="mt-0.5 flex flex-wrap gap-x-2 text-[11px] text-muted">
                  {distance !== '—' && <span>{distance}</span>}
                  {duration !== '—' && <span>· {duration}</span>}
                </div>
              )}
            </div>
          </li>
        );
      })}
    </ol>
  );
}

function TransitSegments({ segments }: { segments: Record<string, unknown>[] }): ReactNode {
  return (
    <ol className="flex flex-col gap-1.5">
      {segments.map((segment, index) => {
        const walking = isRecord(segment.walking) ? segment.walking : null;
        const bus = isRecord(segment.bus) ? segment.bus : null;
        const buslines = bus ? recordsOf(bus.buslines) : [];
        const railway = isRecord(segment.railway) ? segment.railway : null;
        return (
          <li key={index} className="rounded-lg border border-separator/60 bg-default/50 px-2 py-1.5">
            {walking && (
              <div className="flex items-center gap-1.5 text-[11px] text-muted">
                <span>🚶</span>
                <span>
                  {t('route_walk', '步行')} {formatDistance(numOf(walking.distance))}
                  {numOf(walking.duration) != null ? ` · ${formatDuration(numOf(walking.duration))}` : ''}
                </span>
              </div>
            )}
            {buslines.map((line, lineIndex) => (
              <div key={lineIndex} className="mt-1 first:mt-0">
                <div className="flex items-center gap-1.5 text-xs">
                  <Pill tone="accent">🚌 {text(line.name) || t('route_bus', '公交')}</Pill>
                  {numOf(line.distance) != null && (
                    <span className="text-[11px] text-muted">{formatDistance(numOf(line.distance))}</span>
                  )}
                </div>
                <div className="mt-1 flex flex-wrap items-center gap-x-1.5 text-[11px] text-muted">
                  <span className="text-foreground/80">{text(line.departure_stop) || '—'}</span>
                  <span>→</span>
                  <span className="text-foreground/80">{text(line.arrival_stop) || '—'}</span>
                  {Array.isArray(line.via_stops) && line.via_stops.length > 0 && (
                    <span>
                      ({t('route_via', '途经 {n} 站').replace('{n}', String(line.via_stops.length))})
                    </span>
                  )}
                </div>
              </div>
            ))}
            {railway && (
              <div className="mt-1 flex items-center gap-1.5 text-xs">
                <Pill tone="success">🚄 {text(railway.name) || t('route_train', '铁路')}</Pill>
                {text(railway.trip) && <span className="truncate text-[11px] text-muted">{text(railway.trip)}</span>}
              </div>
            )}
            {!walking && !buslines.length && !railway && (
              <div className="text-[11px] text-muted">
                {text(segment.entrance) || text(segment.exit) || '—'}
              </div>
            )}
          </li>
        );
      })}
    </ol>
  );
}

export function RouteView({ data, tool }: ToolViewProps): ReactNode {
  const [plan, setPlan] = useState(0);
  if (!isRecord(data)) return null;

  /* -------------------------------------------------- distance measurement */
  const distances = recordsOf(data.results);
  if (distances.length && distances[0]?.distance != null) {
    return (
      <div className="flex flex-col gap-1.5">
        {distances.slice(0, 8).map((item, index) => (
          <div
            key={index}
            className="flex items-center justify-between gap-2 rounded-lg border border-separator/60 bg-default/50 px-2.5 py-1.5 text-xs"
          >
            <span className="text-muted">
              {t('route_pair', '路段 {n}').replace('{n}', String(index + 1))}
            </span>
            <span className="flex items-center gap-2 font-mono tabular-nums">
              <span className="text-accent">{formatDistance(numOf(item.distance))}</span>
              {numOf(item.duration) != null && (
                <span className="text-muted">{formatDuration(numOf(item.duration))}</span>
              )}
            </span>
          </div>
        ))}
      </div>
    );
  }

  /* ------------------------------------------------------------ transit */
  const transits = recordsOf(data.transits);
  if (transits.length) {
    const current = transits[Math.min(plan, transits.length - 1)];
    const segments = recordsOf(current.segments);
    return (
      <div className="flex flex-col gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <Pill tone="accent">
            {formatDuration(numOf(current.duration))}
          </Pill>
          {numOf(current.walking_distance) != null && (
            <span className="text-[11px] text-muted">
              {t('route_walking_total', '步行 {d}').replace(
                '{d}',
                formatDistance(numOf(current.walking_distance)),
              )}
            </span>
          )}
          {transits.length > 1 && (
            <div className="ml-auto flex gap-1">
              {transits.slice(0, 4).map((_, index) => (
                <button
                  key={index}
                  type="button"
                  onClick={() => setPlan(index)}
                  className={`rounded-md px-1.5 py-0.5 text-[10px] font-medium transition ${
                    index === plan ? 'bg-accent/15 text-accent' : 'bg-default text-muted hover:text-foreground'
                  }`}
                >
                  #{index + 1}
                </button>
              ))}
            </div>
          )}
        </div>
        <TransitSegments segments={segments} />
      </div>
    );
  }

  /* ------------------------------------------------------------- paths */
  const paths = recordsOf(data.paths);
  if (!paths.length) return null;
  const current = paths[Math.min(plan, paths.length - 1)];
  const steps = recordsOf(current.steps);

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <Pill tone="accent">{formatDistance(numOf(current.distance))}</Pill>
        <Pill>{formatDuration(numOf(current.duration))}</Pill>
        {numOf(current.tolls) != null && numOf(current.tolls)! > 0 && (
          <Pill tone="warning">
            {t('route_tolls', '过路费 {v} 元').replace('{v}', String(numOf(current.tolls)))}
          </Pill>
        )}
        <span className="text-[11px] text-muted">
          {t('route_steps_count', '{n} 段导航').replace('{n}', String(steps.length))}
        </span>
        {paths.length > 1 && (
          <div className="ml-auto flex gap-1">
            {paths.slice(0, 4).map((_, index) => (
              <button
                key={index}
                type="button"
                onClick={() => setPlan(index)}
                className={`rounded-md px-1.5 py-0.5 text-[10px] font-medium transition ${
                  index === plan ? 'bg-accent/15 text-accent' : 'bg-default text-muted hover:text-foreground'
                }`}
              >
                #{index + 1}
              </button>
            ))}
          </div>
        )}
      </div>
      <ToolSection title={t('route_steps', '导航步骤')}>
        <StepList steps={steps} tone="accent" />
      </ToolSection>
      {tool.name === 'amap_direction_transit' && text(data.distance) && (
        <div className="text-[11px] text-muted">
          {t('route_total_distance', '全程 {d}').replace('{d}', formatDistance(numOf(data.distance)))}
        </div>
      )}
    </div>
  );
}
