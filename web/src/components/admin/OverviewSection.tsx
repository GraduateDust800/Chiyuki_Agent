import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { Button, Spinner } from '@heroui/react';
import { t } from '../../lib/i18n';
import type { AdminOverview, AdminStats } from '../../types';
import { Badge, BarList, Card, StatCard } from './ui';
import { TrendChart, formatCompact, type TrendPoint } from './TrendChart';

type RangeKey = '24h' | '7d' | '30d';
type MetricKey = 'requests' | 'messages' | 'tokens' | 'cache';

/** 自动刷新间隔（毫秒） */
const AUTO_REFRESH_MS = 30_000;
/** 自动刷新开关的本地存储键 */
const AUTO_REFRESH_STORAGE_KEY = 'chiyuki.admin.overview.autoRefresh';

const RANGES: { key: RangeKey; labelKey: string; label: string }[] = [
  { key: '24h', labelKey: 'admin_stats_range_24h', label: '24h' },
  { key: '7d', labelKey: 'admin_stats_range_7d', label: '7d' },
  { key: '30d', labelKey: 'admin_stats_range_30d', label: '30d' },
];

const METRICS: { key: MetricKey; labelKey: string; label: string }[] = [
  { key: 'requests', labelKey: 'admin_stats_metric_requests', label: '请求' },
  { key: 'messages', labelKey: 'admin_stats_metric_messages', label: '消息' },
  { key: 'tokens', labelKey: 'admin_stats_metric_tokens', label: 'Token' },
  { key: 'cache', labelKey: 'admin_stats_metric_cache', label: '缓存' },
];

export function OverviewSection({
  onStatus,
}: {
  onStatus: (msg: string, kind?: string) => void;
}): ReactNode {
  const [overview, setOverview] = useState<AdminOverview | null>(null);
  const [stats, setStats] = useState<AdminStats | null>(null);
  const [range, setRange] = useState<RangeKey>('24h');
  const [metric, setMetric] = useState<MetricKey>('requests');
  const [loading, setLoading] = useState(true);
  const [statsLoading, setStatsLoading] = useState(true);
  const [lastUpdated, setLastUpdated] = useState<number | null>(null);
  const [autoRefresh, setAutoRefresh] = useState<boolean>(() => {
    try {
      const saved = window.localStorage.getItem(AUTO_REFRESH_STORAGE_KEY);
      return saved == null ? true : saved === '1';
    } catch {
      return true;
    }
  });
  const inFlight = useRef(false);

  const loadOverview = useCallback(async (silent = false) => {
    try {
      const res = await fetch('/api/admin/overview');
      const json = await res.json();
      if (json.success) {
        setOverview(json);
      } else if (!silent) {
        onStatus(json.error || 'load failed', 'err');
      }
    } catch (e) {
      if (!silent) onStatus(String(e), 'err');
    } finally {
      if (!silent) setLoading(false);
    }
  }, [onStatus]);

  const loadStats = useCallback(async (key: RangeKey, silent = false) => {
    if (!silent) setStatsLoading(true);
    try {
      const res = await fetch(`/api/admin/stats?range=${key}`);
      const json = await res.json();
      if (json.success) {
        setStats(json);
        if (!silent) onStatus('');
      } else if (!silent) {
        onStatus(json.error || 'load failed', 'err');
      }
    } catch (e) {
      if (!silent) onStatus(String(e), 'err');
    } finally {
      if (!silent) setStatsLoading(false);
    }
  }, [onStatus]);

  /** 同时拉取概览与统计；silent=true 时不显示加载态（用于后台自动刷新，避免闪烁） */
  const reload = useCallback(async (silent: boolean) => {
    if (inFlight.current) return;
    inFlight.current = true;
    try {
      await Promise.all([loadOverview(silent), loadStats(range, silent)]);
      setLastUpdated(Date.now());
    } finally {
      inFlight.current = false;
    }
  }, [loadOverview, loadStats, range]);

  useEffect(() => {
    loadOverview();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    loadStats(range);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [range]);

  // 记住自动刷新开关状态
  useEffect(() => {
    try {
      window.localStorage.setItem(AUTO_REFRESH_STORAGE_KEY, autoRefresh ? '1' : '0');
    } catch {
      /* 隐私模式下忽略 */
    }
  }, [autoRefresh]);

  // 定时自动刷新：页面不可见时跳过，重新可见时立刻补一次
  useEffect(() => {
    if (!autoRefresh) return;
    const tick = () => {
      if (document.visibilityState === 'visible') void reload(true);
    };
    const timer = window.setInterval(tick, AUTO_REFRESH_MS);
    const onVisibilityChange = () => {
      if (document.visibilityState === 'visible') tick();
    };
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, [autoRefresh, reload]);

  const points = useMemo<TrendPoint[]>(() => {
    if (!stats) return [];
    const hourly = stats.granularity === 'hour';
    return stats.series.map((point) => {
      const date = new Date(point.ts * 1000);
      const label = hourly
        ? `${String(date.getHours()).padStart(2, '0')}:00`
        : `${date.getMonth() + 1}/${date.getDate()}`;
      const value =
        metric === 'requests' ? point.requests
          : metric === 'messages' ? point.messages
            : metric === 'cache' ? point.cache_hit_tokens
              : point.tokens;
      return { label, value };
    });
  }, [stats, metric]);

  const refresh = () => {
    setLoading(true);
    void reload(false);
  };

  if (loading && !overview && !stats) {
    return (
      <div className="flex h-full items-center justify-center">
        <Spinner />
      </div>
    );
  }

  const today = stats?.today;
  const errorRate = today && today.requests > 0
    ? ((today.errors / today.requests) * 100).toFixed(1)
    : '0';
  const cacheRate = today?.cache_hit_rate ?? null;
  const memory = stats?.system.memory || {};
  const memoryPct = memory.rss && memory.total
    ? Math.round((memory.rss / memory.total) * 100)
    : null;

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-4 p-3 sm:p-5">
      {/* ------------------------------------------------------- today's KPIs */}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-4">
        <StatCard
          label={t('admin_stats_today_requests', '今日请求')}
          value={formatNumber(today?.requests ?? 0)}
          sub={t('admin_stats_today_requests_sub', '失败 {errors} · 错误率 {rate}%')
            .replace('{errors}', formatNumber(today?.errors ?? 0))
            .replace('{rate}', errorRate)}
          accent
        />
        <StatCard
          label={t('admin_stats_today_messages', '今日消息')}
          value={formatNumber((today?.user_messages ?? 0) + (today?.assistant_messages ?? 0))}
          sub={t('admin_stats_today_messages_sub', '用户 {user}')
            .replace('{user}', formatNumber(today?.user_messages ?? 0))}
        />
        <StatCard
          label={t('admin_stats_today_tokens', '今日 Token')}
          value={formatCompact(today?.total_tokens ?? 0)}
          sub={t('admin_stats_today_tokens_sub', '输入 {prompt} / 输出 {completion}')
            .replace('{prompt}', formatCompact(today?.prompt_tokens ?? 0))
            .replace('{completion}', formatCompact(today?.completion_tokens ?? 0))}
        />
        <StatCard
          label={t('admin_stats_today_cache', '今日缓存命中')}
          value={cacheRate == null ? '—' : `${(cacheRate * 100).toFixed(1)}%`}
          sub={cacheRate == null
            ? t('admin_stats_cache_none', '服务端未上报缓存信息')
            : t('admin_stats_cache_sub', '命中 {hit} / 可缓存 {total}')
              .replace('{hit}', formatCompact(today?.cache_hit_tokens ?? 0))
              .replace('{total}', formatCompact(today?.cache_tokens ?? 0))}
        />
        <StatCard
          label={t('admin_stats_today_tools', '今日工具调用')}
          value={formatNumber(today?.tool_calls ?? 0)}
          sub={t('admin_stats_today_tools_sub', '失败 {errors}')
            .replace('{errors}', formatNumber(today?.tool_errors ?? 0))}
        />
        <StatCard
          label={t('admin_stats_uptime', '运行时长')}
          value={formatDuration(stats?.system.uptime ?? 0)}
          sub={stats?.system.started
            ? t('admin_stats_uptime_sub', '自 {since}')
              .replace('{since}', new Date(stats.system.started * 1000).toLocaleString())
            : undefined}
        />
        <StatCard
          label={t('admin_stats_memory', '内存占用')}
          value={memory.rss ? formatBytes(memory.rss) : '—'}
          sub={memoryPct != null
            ? t('admin_stats_memory_sub', '占系统 {pct}%').replace('{pct}', String(memoryPct))
            : undefined}
        />
      </div>

      {/* --------------------------------------------------------- trend chart */}
      <Card
        title={t('admin_stats_trend', '调用趋势')}
        description={t('admin_stats_trend_desc', '统计自服务启动后开始累计')}
        actions={
          <div className="flex flex-wrap items-center justify-end gap-1.5">
            <Segmented
              options={RANGES.map((item) => ({ key: item.key, label: t(item.labelKey, item.label) }))}
              value={range}
              onChange={(key) => setRange(key as RangeKey)}
            />
            <Segmented
              options={METRICS.map((item) => ({ key: item.key, label: t(item.labelKey, item.label) }))}
              value={metric}
              onChange={(key) => setMetric(key as MetricKey)}
            />
          </div>
        }
      >
        <div className={statsLoading ? 'opacity-60 transition-opacity' : 'transition-opacity'}>
          <TrendChart
            points={points}
            formatValue={(value) =>
              metric === 'tokens' || metric === 'cache'
                ? `${formatCompact(value)} tokens`
                : formatNumber(value)}
            emptyText={t('admin_stats_empty', '暂无数据，聊天几轮后这里就会有曲线了')}
          />
        </div>
      </Card>

      {/* ------------------------------------------------------------ rankings */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <Card
          title={t('admin_stats_models', '模型调用')}
          description={t('admin_stats_models_desc', '按窗口内请求次数排序')}
        >
          <BarList
            items={(stats?.models ?? []).slice(0, 6).map((item) => ({
              label: item.name,
              value: item.requests,
              hint: [
                item.tokens ? `· ${formatCompact(item.tokens)} tok` : '',
                item.cache_hit_rate != null
                  ? `· ${t('admin_stats_cache_short', '缓存')} ${Math.round(item.cache_hit_rate * 100)}%`
                  : '',
              ].filter(Boolean).join(' ') || undefined,
            }))}
            emptyText={t('admin_stats_empty_short', '暂无数据')}
          />
        </Card>
        <Card
          title={t('admin_stats_platforms', '平台消息')}
          description={t('admin_stats_platforms_desc', '按窗口内消息条数排序')}
        >
          <BarList
            items={(stats?.platforms ?? []).slice(0, 6).map((item) => ({
              label: platformLabel(item.name),
              value: item.messages,
            }))}
            emptyText={t('admin_stats_empty_short', '暂无数据')}
          />
        </Card>
        <Card
          title={t('admin_stats_tools', '工具使用')}
          description={t('admin_stats_tools_desc', '按窗口内调用次数排序')}
        >
          <BarList
            items={(stats?.tools ?? []).slice(0, 6).map((item) => ({
              label: item.name,
              value: item.calls,
              hint: item.errors ? `· ${item.errors} err` : undefined,
            }))}
            emptyText={t('admin_stats_empty_short', '暂无数据')}
          />
        </Card>
      </div>

      {/* --------------------------------------------------- config & system */}
      {overview && (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <Card title={t('admin_overview_models', '模型配置')}>
            <div className="flex flex-col divide-y divide-separator">
              {([
                { role: t('admin_model_main', '主模型'), info: overview.models.main },
                { role: t('admin_model_summary', '摘要模型'), info: overview.models.summary },
                { role: t('admin_model_vision', '视觉模型'), info: overview.models.vision },
              ]).map((row) => (
                <div key={row.role} className="flex items-center gap-3 py-2 first:pt-0 last:pb-0">
                  <div className="w-20 shrink-0 text-xs text-muted">{row.role}</div>
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-sm font-medium">
                      {row.info.configured ? row.info.model : t('admin_model_unset', '未配置')}
                    </div>
                    <div className="truncate text-[11px] text-muted">{row.info.base_url || '—'}</div>
                  </div>
                  {row.info.supports_vision && (
                    <Badge tone="accent">{t('admin_model_vision_badge', '视觉')}</Badge>
                  )}
                  <Badge tone={row.info.has_key ? 'success' : 'danger'}>
                    {row.info.has_key
                      ? t('admin_model_key_set', '密钥已设置')
                      : t('admin_model_key_missing', '缺少密钥')}
                  </Badge>
                </div>
              ))}
            </div>
          </Card>

          <Card title={t('admin_overview_system', '系统信息')}>
            <dl className="flex flex-col gap-2 text-sm">
              <InfoRow label={t('admin_info_version', '版本')} value={overview.app.version} />
              <InfoRow label={t('admin_info_python', 'Python')} value={overview.app.python} />
              <InfoRow label={t('admin_info_platform', '系统')} value={overview.app.platform} />
              <InfoRow label={t('admin_info_language', '语言')} value={overview.app.language} />
              <InfoRow label={t('admin_info_root', '项目根目录')} value={overview.app.project_root} mono />
              <InfoRow label={t('admin_info_config', '配置文件')} value={overview.app.config_path} mono />
              <InfoRow
                label={t('admin_info_memory', '长期记忆')}
                value={
                  overview.memory.enabled
                    ? typeof overview.memory.total === 'number'
                      ? `${overview.memory.total}`
                      : t('admin_memory_on', '已启用')
                    : t('admin_memory_off', '未启用')
                }
              />
            </dl>
          </Card>
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="text-[11px] text-muted">
          {stats?.oldest_day
            ? t('admin_stats_since', '数据起始于 {day}')
              .replace('{day}', stats.oldest_day)
            : ''}
          {lastUpdated != null && (
            <span className="ml-1.5">
              {stats?.oldest_day ? '· ' : ''}
              {t('admin_stats_updated_at', '更新于 {time}')
                .replace('{time}', new Date(lastUpdated).toLocaleTimeString())}
            </span>
          )}
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            role="switch"
            aria-checked={autoRefresh}
            onClick={() => setAutoRefresh((value) => !value)}
            title={t('admin_stats_auto_refresh_desc', '每 {sec} 秒自动刷新一次')
              .replace('{sec}', String(Math.round(AUTO_REFRESH_MS / 1000)))}
            className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11px] transition-colors ${
              autoRefresh
                ? 'border-accent/50 bg-accent-soft text-accent-soft-foreground'
                : 'border-border text-muted hover:text-foreground'
            }`}
          >
            <span className={`h-1.5 w-1.5 rounded-full ${autoRefresh ? 'bg-success' : 'bg-default'}`} />
            {t('admin_stats_auto_refresh', '自动刷新')}
            <span className="opacity-70">{Math.round(AUTO_REFRESH_MS / 1000)}s</span>
          </button>
          <Button variant="secondary" size="sm" onPress={refresh} isDisabled={loading || statsLoading}>
            {t('admin_refresh', '刷新')}
          </Button>
        </div>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ helpers */

function Segmented({
  options,
  value,
  onChange,
}: {
  options: { key: string; label: string }[];
  value: string;
  onChange: (key: string) => void;
}): ReactNode {
  return (
    <div className="flex items-center gap-0.5 rounded-lg border border-border bg-surface-secondary p-0.5">
      {options.map((option) => (
        <button
          key={option.key}
          type="button"
          onClick={() => onChange(option.key)}
          className={`rounded-md px-2 py-1 text-[11px] transition-colors ${
            value === option.key
              ? 'bg-accent-soft font-medium text-accent-soft-foreground'
              : 'text-muted hover:text-foreground'
          }`}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

function InfoRow({ label, value, mono }: { label: string; value: string; mono?: boolean }): ReactNode {
  return (
    <div className="flex items-start gap-3">
      <dt className="w-24 shrink-0 text-xs text-muted">{label}</dt>
      <dd className={`min-w-0 flex-1 break-all text-[13px] ${mono ? 'font-mono' : ''}`}>
        {value || '—'}
      </dd>
    </div>
  );
}

function formatNumber(value: number): string {
  if (!Number.isFinite(value)) return '0';
  return Math.round(value).toLocaleString('en-US');
}

function formatBytes(bytes: number): string {
  const mb = bytes / (1024 * 1024);
  if (mb >= 1024) return `${(mb / 1024).toFixed(1)} GB`;
  return `${Math.round(mb)} MB`;
}

function formatDuration(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds));
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  if (days > 0) return `${days}d ${hours}h`;
  if (hours > 0) return `${hours}h ${minutes}m`;
  return `${minutes}m`;
}

const PLATFORM_LABELS: Record<string, string> = {
  web: 'WebUI',
  qq: 'QQ',
  cli: 'CLI',
  telegram: 'Telegram',
  discord: 'Discord',
};

function platformLabel(name: string): string {
  return PLATFORM_LABELS[name] || name || '—';
}
