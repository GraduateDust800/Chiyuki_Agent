import type { ReactNode } from 'react';
import { getLang, t } from '../../../lib/i18n';
import { isRecord, recordsOf, text, ToolSection, type ToolViewProps } from './shared';

function iconFor(weather: string): string {
  const w = weather || '';
  if (/雷/.test(w)) return '⛈️';
  if (/雪|冰|雹/.test(w)) return '❄️';
  if (/雨/.test(w)) return '🌧️';
  if (/雾|霾|沙|尘/.test(w)) return '🌫️';
  if (/阴/.test(w)) return '☁️';
  if (/多云/.test(w)) return '⛅';
  if (/晴/.test(w)) return '☀️';
  return '🌤️';
}

const WEEK_ZH = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];
const WEEK_EN = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

function weekdayLabel(value: string): string {
  const n = Number(value);
  if (!Number.isInteger(n) || n < 1 || n > 7) return value;
  return (getLang().startsWith('zh') ? WEEK_ZH : WEEK_EN)[n - 1];
}

function dayLabel(week: string, index: number): string {
  if (week) return weekdayLabel(week);
  if (index === 0) return t('weather_today', '今天');
  if (index === 1) return t('weather_tomorrow', '明天');
  return t('weather_day_after', '后天');
}

export function WeatherView({ data }: ToolViewProps): ReactNode {
  if (!isRecord(data)) return null;
  const forecasts = recordsOf(data.forecasts);
  if (!forecasts.length) return null;

  const city = text(data.city) || t('weather_unknown_city', '未知城市');
  const today = forecasts[0];
  const dayTemp = text(today.daytemp);
  const nightTemp = text(today.nighttemp);
  const dayWeather = text(today.dayweather);
  const nightWeather = text(today.nightweather);

  return (
    <div className="flex flex-col gap-2.5">
      <div className="flex items-center justify-between gap-3 rounded-xl border border-accent/25 bg-gradient-to-br from-accent/15 via-accent/5 to-transparent px-3 py-2.5">
        <div className="min-w-0">
          <div className="truncate text-sm font-semibold">{city}</div>
          <div className="mt-0.5 truncate text-xs text-muted">
            {dayWeather}
            {nightWeather && nightWeather !== dayWeather ? ` / ${nightWeather}` : ''}
            {text(today.daywind)
              ? t('weather_wind_line', ' · {wind}风 {power}级')
                  .replace('{wind}', text(today.daywind))
                  .replace('{power}', text(today.daypower))
              : ''}
          </div>
        </div>
        <div className="shrink-0 text-right">
          <div className="text-2xl leading-none">{iconFor(dayWeather)}</div>
          <div className="mt-1 font-mono text-sm tabular-nums">
            <span className="text-accent">{dayTemp || '—'}°</span>
            <span className="mx-1 text-muted/50">/</span>
            <span className="text-muted">{nightTemp || '—'}°</span>
          </div>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-3">
        {forecasts.slice(0, 6).map((cast, index) => (
          <div
            key={`${text(cast.date)}-${index}`}
            className="flex items-center gap-2 rounded-lg border border-separator/60 bg-default/50 px-2 py-1.5"
          >
            <span className="text-base leading-none">{iconFor(text(cast.dayweather))}</span>
            <div className="min-w-0 flex-1">
              <div className="truncate text-[11px] font-medium">
                {dayLabel(text(cast.week), index)}
                {text(cast.date) ? <span className="ml-1 text-muted/70">{text(cast.date)}</span> : null}
              </div>
              <div className="truncate text-[11px] text-muted">{text(cast.dayweather) || '—'}</div>
            </div>
            <div className="shrink-0 font-mono text-[11px] tabular-nums">
              <span className="text-accent">{text(cast.daytemp) || '—'}°</span>
              <span className="text-muted/50">/</span>
              <span className="text-muted">{text(cast.nighttemp) || '—'}°</span>
            </div>
          </div>
        ))}
      </div>

      {forecasts[0] && text(forecasts[0].nightwind) && (
        <ToolSection>
          <div className="flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-muted">
            <span>
              {t('weather_night', '夜间')} {text(forecasts[0].nightwind)}
              {t('weather_wind_unit', '风')} {text(forecasts[0].nightpower)}
              {t('weather_level_unit', '级')}
            </span>
          </div>
        </ToolSection>
      )}
    </div>
  );
}
