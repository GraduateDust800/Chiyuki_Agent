import { useState, type ReactNode } from 'react';
import { t } from '../../../lib/i18n';
import {
  formatDistance,
  type ToolViewProps,
  isRecord,
  KeyValueGrid,
  numOf,
  Pill,
  recordsOf,
  ShowMore,
  text,
  ToolSection,
} from './shared';

function mapLink(location: string): string | null {
  if (!/^-?\d+(\.\d+)?,-?\d+(\.\d+)?$/.test(location.trim())) return null;
  return `https://uri.amap.com/marker?position=${location.trim()}&name=${encodeURIComponent(t('place_marker_name', '位置'))}`;
}

function Coord({ value }: { value: string }): ReactNode {
  const href = mapLink(value);
  if (!href) return <span className="font-mono text-[11px]">{value}</span>;
  return (
    <a
      href={href}
      target="_blank"
      rel="noreferrer"
      className="inline-flex items-center gap-1 font-mono text-[11px] text-accent hover:underline"
    >
      {value}
      <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
        <path d="M18 13v6a2 2 0 01-2 2H5a2 2 0 01-2-2V8a2 2 0 012-2h6" />
        <polyline points="15 3 21 3 21 9" />
        <line x1="10" y1="14" x2="21" y2="3" />
      </svg>
    </a>
  );
}

function PoiList({ pois }: { pois: Record<string, unknown>[] }): ReactNode {
  const [limit, setLimit] = useState(8);
  const shown = pois.slice(0, limit);
  return (
    <div className="flex flex-col gap-1">
      {shown.map((poi, index) => {
        const location = text(poi.location);
        const distance = numOf(poi.distance);
        return (
          <div
            key={`${text(poi.id) || index}`}
            className="rounded-lg border border-separator/60 bg-default/50 px-2.5 py-1.5"
          >
            <div className="flex items-start gap-2">
              <span className="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-accent/15 text-[10px] font-semibold tabular-nums text-accent">
                {index + 1}
              </span>
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-xs font-medium">{text(poi.name) || '—'}</span>
                  {text(poi.type) && <Pill>{text(poi.type).split(';').pop()}</Pill>}
                  {distance != null && <Pill tone="accent">{formatDistance(distance)}</Pill>}
                </div>
                {text(poi.address) && (
                  <div className="mt-0.5 truncate text-[11px] text-muted" title={text(poi.address)}>
                    {text(poi.address)}
                  </div>
                )}
                {location && (
                  <div className="mt-0.5">
                    <Coord value={location} />
                  </div>
                )}
              </div>
            </div>
          </div>
        );
      })}
      <ShowMore total={pois.length} shown={Math.min(limit, pois.length)} onMore={() => setLimit((v) => v + 12)} />
    </div>
  );
}

export function PlaceView({ data, tool }: ToolViewProps): ReactNode {
  if (!isRecord(data)) return null;

  /* ------------------------------------------------------------- POI list */
  const pois = recordsOf(data.pois);
  if (pois.length) {
    const suggestion = isRecord(data.suggestion) ? data.suggestion : null;
    const cities = suggestion ? recordsOf(suggestion.cities) : [];
    return (
      <div className="flex flex-col gap-2">
        {cities.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-[11px] text-muted">{t('place_related_cities', '相关城市')}</span>
            {cities.slice(0, 6).map((city, index) => (
              <Pill key={index}>
                {text(city.name)}
                {text(city.num) ? ` · ${text(city.num)}` : ''}
              </Pill>
            ))}
          </div>
        )}
        <ToolSection
          title={t('place_results', '搜索结果')}
          right={<span className="text-[10px] tabular-nums text-muted">{pois.length}</span>}
        >
          <PoiList pois={pois} />
        </ToolSection>
      </div>
    );
  }

  /* --------------------------------------------------------------- detail */
  if (tool.name === 'amap_search_detail' && text(data.name)) {
    const photos = isRecord(data.photos) ? text(data.photos.url) : '';
    return (
      <div className="flex flex-col gap-2">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-sm font-semibold">{text(data.name)}</span>
          {text(data.type) && <Pill>{text(data.type).split(';').pop()}</Pill>}
        </div>
        <KeyValueGrid
          items={[
            [t('place_address', '地址'), text(data.address)],
            [t('place_city', '城市'), text(data.city)],
            [t('place_area', '商圈'), text(data.business_area)],
            [t('place_location', '坐标'), text(data.location) ? <Coord value={text(data.location)} /> : ''],
            [
              t('place_website', '网站'),
              text(data.website) ? (
                <a href={text(data.website)} target="_blank" rel="noreferrer" className="break-all text-accent hover:underline">
                  {text(data.website)}
                </a>
              ) : (
                ''
              ),
            ],
          ]}
        />
        {photos && <img src={photos} alt={text(data.name)} className="max-h-52 w-full rounded-lg object-cover" />}
      </div>
    );
  }

  /* --------------------------------------------------------- geo / region */
  const geo = recordsOf(data.results);
  if (geo.length && (geo[0].location || geo[0].adcode)) {
    const first = geo[0];
    return (
      <div className="flex flex-col gap-2">
        <div className="rounded-xl border border-accent/25 bg-accent/5 px-2.5 py-2">
          <div className="break-words text-xs font-medium">
            {[text(first.country), text(first.province), text(first.city), text(first.district), text(first.street)]
              .filter(Boolean)
              .join(' ')}
            {text(first.number)}
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-2 text-[11px] text-muted">
            {text(first.location) && <Coord value={text(first.location)} />}
            {text(first.adcode) && <span>adcode {text(first.adcode)}</span>}
            {text(first.level) && <Pill>{text(first.level)}</Pill>}
          </div>
        </div>
        {geo.length > 1 && (
          <ToolSection title={t('place_more_matches', '其他匹配')}>
            <PoiList
              pois={geo.slice(1).map((item) => ({
                name: [text(item.province), text(item.city), text(item.district), text(item.street)].filter(Boolean).join(' '),
                address: text(item.level),
                location: text(item.location),
              }))}
            />
          </ToolSection>
        )}
      </div>
    );
  }

  if (text(data.formatted_address) || text(data.township) || text(data.rectangle)) {
    return (
      <div className="flex flex-col gap-2">
        {text(data.formatted_address) && (
          <div className="rounded-xl border border-accent/25 bg-accent/5 px-2.5 py-2 text-xs">
            {text(data.formatted_address)}
          </div>
        )}
        <KeyValueGrid
          items={[
            [t('place_province', '省份'), text(data.province)],
            [t('place_city', '城市'), text(data.city)],
            [t('place_district', '区县'), text(data.district)],
            [t('place_township', '乡镇'), text(data.township)],
            [t('place_street', '街道'), text(data.street)],
            [t('place_adcode', 'adcode'), text(data.adcode)],
            [t('place_bounds', '范围'), text(data.rectangle)],
          ]}
        />
      </div>
    );
  }

  return null;
}
