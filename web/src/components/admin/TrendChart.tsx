import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';

/**
 * Lightweight dependency-free line/area chart for the admin dashboard.
 *
 * The WebUI bundle deliberately avoids pulling in a charting library for one
 * view, so this draws the SVG by hand: it resizes with its container, shows
 * grid lines with rounded axis labels, and reveals a hover crosshair plus a
 * tooltip with the exact value.
 */

export interface TrendPoint {
  /** X-axis label (already formatted, e.g. "14:00" or "10/24"). */
  label: string;
  value: number;
}

export function TrendChart({
  points,
  height = 210,
  color = 'var(--accent)',
  formatValue = (n: number) => String(n),
  emptyText,
}: {
  points: TrendPoint[];
  height?: number;
  color?: string;
  formatValue?: (n: number) => string;
  emptyText?: string;
}): ReactNode {
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const [width, setWidth] = useState(640);
  const [hover, setHover] = useState<number | null>(null);

  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const update = () => setWidth(Math.max(240, el.clientWidth || 640));
    update();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const padding = { top: 14, right: 12, bottom: 26, left: 46 };
  const innerW = Math.max(1, width - padding.left - padding.right);
  const innerH = Math.max(1, height - padding.top - padding.bottom);

  const { step, top } = useMemo(() => {
    const max = Math.max(1, ...points.map((p) => p.value));
    const rawStep = max / 4;
    const magnitude = 10 ** Math.floor(Math.log10(rawStep));
    const normalized = rawStep / magnitude;
    const multiplier = normalized <= 1 ? 1 : normalized <= 2 ? 2 : normalized <= 2.5 ? 2.5 : normalized <= 5 ? 5 : 10;
    const niceStep = multiplier * magnitude;
    return { step: niceStep, top: niceStep * 4 };
  }, [points]);

  const total = useMemo(() => points.reduce((sum, p) => sum + p.value, 0), [points]);

  const xAt = (index: number) => {
    if (points.length <= 1) return padding.left + innerW / 2;
    return padding.left + (innerW * index) / (points.length - 1);
  };
  const yAt = (value: number) =>
    padding.top + innerH - (Math.min(Math.max(value, 0), top) / top) * innerH;

  const linePath = useMemo(() => {
    if (!points.length) return '';
    return points
      .map((p, i) => `${i === 0 ? 'M' : 'L'}${xAt(i).toFixed(2)},${yAt(p.value).toFixed(2)}`)
      .join(' ');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [points, width, height, top]);

  const areaPath = useMemo(() => {
    if (!points.length) return '';
    const baseY = padding.top + innerH;
    return `${linePath} L${xAt(points.length - 1).toFixed(2)},${baseY} L${xAt(0).toFixed(2)},${baseY} Z`;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [linePath, width, height]);

  const xLabels = useMemo(() => {
    if (!points.length) return [] as { index: number; x: number }[];
    const count = Math.min(6, points.length);
    if (count === 1) return [{ index: 0, x: xAt(0) }];
    const indices = new Set<number>();
    for (let i = 0; i < count; i += 1) {
      indices.add(Math.round((i * (points.length - 1)) / (count - 1)));
    }
    return [...indices].sort((a, b) => a - b).map((index) => ({ index, x: xAt(index) }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [points, width]);

  const hoverPoint = hover != null ? points[hover] : null;
  const hoverX = hover != null ? xAt(hover) : 0;

  const onMove = (event: React.MouseEvent<SVGSVGElement>) => {
    if (!points.length) return;
    const rect = event.currentTarget.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const ratio = (x - padding.left) / Math.max(1, innerW);
    const index = Math.round(ratio * Math.max(0, points.length - 1));
    setHover(Math.min(points.length - 1, Math.max(0, index)));
  };

  return (
    <div ref={wrapRef} className="relative w-full select-none">
      <svg
        width="100%"
        height={height}
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label="usage trend"
        onMouseMove={onMove}
        onMouseLeave={() => setHover(null)}
      >
        <defs>
          <linearGradient id="trend-area" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={color} stopOpacity="0.28" />
            <stop offset="100%" stopColor={color} stopOpacity="0.02" />
          </linearGradient>
        </defs>

        {[0, 1, 2, 3, 4].map((index) => {
          const y = padding.top + (innerH * index) / 4;
          const value = top - (top * index) / 4;
          return (
            <g key={index}>
              <line
                x1={padding.left}
                x2={padding.left + innerW}
                y1={y}
                y2={y}
                stroke="var(--separator)"
                strokeDasharray={index === 4 ? undefined : '3 4'}
              />
              <text
                x={padding.left - 8}
                y={y + 3.5}
                textAnchor="end"
                fontSize="10"
                fill="var(--muted, #8a8f98)"
              >
                {formatCompact(value)}
              </text>
            </g>
          );
        })}

        {xLabels.map(({ index, x }) => (
          <text
            key={index}
            x={x}
            y={height - 8}
            textAnchor={index === 0 ? 'start' : index === points.length - 1 ? 'end' : 'middle'}
            fontSize="10"
            fill="var(--muted, #8a8f98)"
          >
            {points[index].label}
          </text>
        ))}

        {points.length > 0 && (
          <>
            <path d={areaPath} fill="url(#trend-area)" />
            <path
              d={linePath}
              fill="none"
              stroke={color}
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </>
        )}

        {hoverPoint && (
          <g>
            <line
              x1={hoverX}
              x2={hoverX}
              y1={padding.top}
              y2={padding.top + innerH}
              stroke={color}
              strokeOpacity="0.35"
              strokeDasharray="3 3"
            />
            <circle cx={hoverX} cy={yAt(hoverPoint.value)} r="3.5" fill={color} />
          </g>
        )}
      </svg>

      {total === 0 && emptyText && (
        <div className="pointer-events-none absolute inset-0 flex items-center justify-center text-xs text-muted">
          {emptyText}
        </div>
      )}

      {hoverPoint && (
        <div
          className="pointer-events-none absolute top-1 z-10 -translate-x-1/2 whitespace-nowrap rounded-lg border border-border bg-surface px-2 py-1 text-[11px] shadow-[var(--surface-shadow)]"
          style={{ left: Math.min(Math.max(hoverX, 60), width - 60) }}
        >
          <div className="text-muted">{hoverPoint.label}</div>
          <div className="font-semibold text-foreground">{formatValue(hoverPoint.value)}</div>
        </div>
      )}
    </div>
  );
}

/** Compact axis label: 1234 → 1.2k, 2500000 → 2.5M. */
export function formatCompact(value: number): string {
  if (!Number.isFinite(value)) return '0';
  if (value >= 1_000_000_000) return `${trim(value / 1_000_000_000)}B`;
  if (value >= 1_000_000) return `${trim(value / 1_000_000)}M`;
  if (value >= 1_000) return `${trim(value / 1_000)}k`;
  return String(Math.round(value));
}

function trim(value: number): string {
  return Number(value.toFixed(value >= 100 ? 0 : 1)).toString();
}
