import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { Button } from '@heroui/react';
import { t } from '../../lib/i18n';
import { confirmDialog } from '../../lib/confirm';
import { showToast } from '../../lib/toast';
import { restartServer, shutdownServer } from '../../lib/serverControl';
import { Badge, Card, StatCard } from './ui';

interface SystemState {
  success: boolean;
  pid: number;
  started: number;
  uptime: number;
  restarting: boolean;
  shutting_down: boolean;
  reason?: string;
  error?: string | null;
  version: string;
  python: string;
  platform: string;
  project_root: string;
  config_path: string;
  log_file: string;
}

const LOG_REFRESH_MS = 3000;
const LINE_OPTIONS = [100, 300, 1000];

export function SystemSection({
  onStatus,
}: {
  onStatus: (msg: string, kind?: string) => void;
}): ReactNode {
  const [state, setState] = useState<SystemState | null>(null);
  const [fetchedAt, setFetchedAt] = useState(() => Date.now());

  const [logLines, setLogLines] = useState<string[]>([]);
  const [logPath, setLogPath] = useState('');
  const [logError, setLogError] = useState('');
  const [logLoading, setLogLoading] = useState(false);
  const [lineCount, setLineCount] = useState(300);
  const [autoRefresh, setAutoRefresh] = useState(true);

  const preRef = useRef<HTMLPreElement>(null);
  const stickToBottom = useRef(true);
  const logInFlight = useRef(false);

  const loadState = useCallback(async (silent = false) => {
    try {
      const res = await fetch('/api/admin/system/state', { cache: 'no-store' });
      const json = await res.json();
      if (json?.success) {
        setState(json as SystemState);
        setFetchedAt(Date.now());
        if (!silent) onStatus('');
      } else if (!silent) {
        onStatus(json?.error || t('admin_system_load_failed', '读取系统状态失败'), 'err');
      }
    } catch (error) {
      if (!silent) onStatus(String(error), 'err');
    }
  }, [onStatus]);

  const loadLogs = useCallback(async (silent = false) => {
    if (logInFlight.current) return;
    logInFlight.current = true;
    if (!silent) setLogLoading(true);
    try {
      const res = await fetch(`/api/admin/system/logs?lines=${lineCount}`, { cache: 'no-store' });
      const json = await res.json();
      if (json?.success) {
        setLogLines(Array.isArray(json.lines) ? json.lines : []);
        setLogPath(String(json.path || ''));
        setLogError('');
      } else {
        setLogLines([]);
        setLogPath(String(json?.path || ''));
        setLogError(String(json?.error || t('admin_system_logs_load_failed', '读取日志失败')));
      }
    } catch (error) {
      setLogError(String(error));
    } finally {
      logInFlight.current = false;
      if (!silent) setLogLoading(false);
    }
  }, [lineCount]);

  useEffect(() => {
    void loadState();
  }, [loadState]);

  // 低频刷新状态（运行时长在本地推进，这里主要更新重启 / 关闭标记）。
  useEffect(() => {
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') void loadState(true);
    }, 15_000);
    return () => window.clearInterval(timer);
  }, [loadState]);

  useEffect(() => {
    void loadLogs();
  }, [loadLogs]);

  // 日志自动刷新：页面不可见时暂停，切回来立刻补一次。
  useEffect(() => {
    if (!autoRefresh) return;
    const tick = () => {
      if (document.visibilityState === 'visible') void loadLogs(true);
    };
    const timer = window.setInterval(tick, LOG_REFRESH_MS);
    const onVisible = () => {
      if (document.visibilityState === 'visible') tick();
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [autoRefresh, loadLogs]);

  // 跟随最新日志滚动，但用户往上翻时不要抢滚动条。
  useEffect(() => {
    const el = preRef.current;
    if (el && stickToBottom.current) el.scrollTop = el.scrollHeight;
  }, [logLines]);

  const doRestart = async () => {
    const ok = await confirmDialog({
      title: t('admin_system_confirm_restart_title', '重启程序？'),
      description: t(
        'admin_system_confirm_restart_desc',
        '正在执行的任务和模型输出会被中断，进程将在几秒内重启。',
      ),
      confirmLabel: t('admin_system_restart_confirm_btn', '重启'),
      danger: true,
    });
    if (!ok) return;
    const accepted = await restartServer();
    if (!accepted) showToast(t('admin_system_restart_failed', '重启请求失败'), 'error');
  };

  const doShutdown = async () => {
    const ok = await confirmDialog({
      title: t('admin_system_confirm_shutdown_title', '停止程序？'),
      description: t(
        'admin_system_confirm_shutdown_desc',
        'WebUI 与 QQ 适配器都会断开，需要手动重新启动（除非由守护进程托管）。',
      ),
      confirmLabel: t('admin_system_shutdown_confirm_btn', '停止'),
      danger: true,
    });
    if (!ok) return;
    const accepted = await shutdownServer();
    if (!accepted) showToast(t('admin_system_shutdown_failed', '关闭请求失败'), 'error');
  };

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-4 p-3 sm:p-5">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-5">
        <StatCard
          accent
          label={t('admin_system_pid', '进程 PID')}
          value={state ? String(state.pid) : '—'}
          sub={state?.version ? `v${state.version}` : undefined}
        />
        <StatCard
          label={t('admin_system_status', '运行状态')}
          value={
            state ? (
              state.restarting ? (
                <Badge tone="accent">{t('admin_system_restarting', '正在重启…')}</Badge>
              ) : state.shutting_down ? (
                <Badge tone="danger">{t('admin_system_stopping', '正在停止…')}</Badge>
              ) : (
                <Badge tone="success">{t('admin_system_running', '运行中')}</Badge>
              )
            ) : (
              '—'
            )
          }
          sub={state?.reason || undefined}
        />
        <StatCard
          label={t('admin_system_uptime', '运行时长')}
          value={state ? <LiveUptime uptime={state.uptime} since={fetchedAt} /> : '—'}
          sub={state ? formatDateTime(state.started) : undefined}
        />
        <StatCard
          label={t('admin_info_python', 'Python')}
          value={state?.python || '—'}
          sub={state?.platform}
        />
        <StatCard
          label={t('admin_system_started', '启动时间')}
          value={state ? formatTime(state.started) : '—'}
          sub={state ? formatDate(state.started) : undefined}
        />
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Card
          title={t('admin_system_actions', '进程操作')}
          description={t(
            'admin_system_actions_desc',
            '这些操作会直接影响整个进程，正在运行的所有会话都会中断。',
          )}
        >
          <div className="flex flex-col divide-y divide-separator">
            <ActionRow
              title={t('admin_system_restart', '重启程序')}
              description={t(
                'admin_system_restart_desc',
                '重新加载配置与插件；服务恢复后页面会自动刷新。',
              )}
            >
              <Button size="sm" variant="danger" onPress={doRestart}>
                {t('admin_system_restart_btn', '重启')}
              </Button>
            </ActionRow>
            <ActionRow
              title={t('admin_system_shutdown', '停止程序')}
              description={t(
                'admin_system_shutdown_desc',
                '关闭当前进程。若由 systemd 等托管，可能会被自动拉起。',
              )}
            >
              <Button size="sm" variant="secondary" onPress={doShutdown}>
                {t('admin_system_shutdown_btn', '停止')}
              </Button>
            </ActionRow>
            <ActionRow
              title={t('admin_system_paths', '运行路径')}
              description={state ? `${state.project_root} · ${state.config_path}` : '—'}
              mono
            >
              <Button size="sm" variant="secondary" onPress={() => void loadState(true)}>
                {t('admin_refresh', '刷新')}
              </Button>
            </ActionRow>
          </div>
        </Card>

        <Card
          title={t('admin_system_logs', '运行日志')}
          description={t('admin_system_logs_desc', '最新 {lines} 行 · 每 3 秒自动刷新')
            .replace('{lines}', String(lineCount))}
          actions={
            <div className="flex items-center gap-1.5">
              <div className="flex items-center gap-0.5 rounded-lg border border-border bg-surface-secondary p-0.5">
                {LINE_OPTIONS.map((option) => (
                  <button
                    key={option}
                    type="button"
                    onClick={() => setLineCount(option)}
                    className={`rounded-md px-2 py-1 text-[11px] transition-colors ${
                      lineCount === option
                        ? 'bg-accent-soft font-medium text-accent-soft-foreground'
                        : 'text-muted hover:text-foreground'
                    }`}
                  >
                    {option}
                  </button>
                ))}
              </div>
              <button
                type="button"
                role="switch"
                aria-checked={autoRefresh}
                onClick={() => setAutoRefresh((value) => !value)}
                className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11px] transition-colors ${
                  autoRefresh
                    ? 'border-accent/50 bg-accent-soft text-accent-soft-foreground'
                    : 'border-border text-muted hover:text-foreground'
                }`}
              >
                <span className={`h-1.5 w-1.5 rounded-full ${autoRefresh ? 'bg-success' : 'bg-default'}`} />
                {t('admin_system_logs_auto', '自动刷新')}
              </button>
            </div>
          }
        >
          <div className="mb-2 flex items-center justify-between gap-2">
            <span className="min-w-0 truncate font-mono text-[11px] text-muted" title={logPath || state?.log_file}>
              {logPath || state?.log_file || 'logs/latest.log'}
            </span>
            <Button
              size="sm"
              variant="secondary"
              onPress={() => void loadLogs(false)}
              isDisabled={logLoading}
            >
              {t('admin_refresh', '刷新')}
            </Button>
          </div>
          <pre
            ref={preRef}
            onScroll={() => {
              const el = preRef.current;
              if (!el) return;
              stickToBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
            }}
            className="h-[320px] overflow-auto rounded-xl border border-border bg-surface-secondary p-3 font-mono text-[11px] leading-relaxed"
          >
            {logError ? (
              <span className="text-warning">{logError}</span>
            ) : logLines.length ? (
              logLines.map((line, index) => (
                <div key={index} className={logLineClass(line)}>
                  {line || '\u00a0'}
                </div>
              ))
            ) : (
              <span className="text-muted">{t('admin_system_logs_empty', '暂无日志')}</span>
            )}
          </pre>
        </Card>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ pieces */

function ActionRow({
  title,
  description,
  children,
  mono,
}: {
  title: string;
  description: string;
  children: ReactNode;
  mono?: boolean;
}): ReactNode {
  return (
    <div className="flex items-center gap-3 py-3 first:pt-0 last:pb-0">
      <div className="min-w-0 flex-1">
        <div className="text-sm font-medium">{title}</div>
        <div
          className={`mt-0.5 break-all text-[11px] leading-relaxed text-muted ${mono ? 'font-mono' : ''}`}
        >
          {description}
        </div>
      </div>
      <div className="shrink-0">{children}</div>
    </div>
  );
}

/* ----------------------------------------------------------------- helpers */

function logLineClass(line: string): string {
  if (/\b(ERROR|CRITICAL|FATAL)\b|Traceback|Exception/.test(line)) return 'text-danger';
  if (/\bWARNING\b/.test(line)) return 'text-warning';
  if (/\bDEBUG\b/.test(line)) return 'text-muted/70';
  return 'text-foreground/80';
}

/**
 * 运行时长每秒自增。独立成组件，避免整页（尤其是几百行日志）每秒重渲染。
 */
function LiveUptime({ uptime, since }: { uptime: number; since: number }): ReactNode {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const seconds = Math.max(0, uptime + Math.floor((now - since) / 1000));
  return <>{formatDuration(seconds)}</>;
}

function formatDuration(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds));
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (days > 0) return `${days}d ${hours}h`;
  if (hours > 0) return `${hours}h ${minutes}m`;
  if (minutes > 0) return `${minutes}m ${secs}s`;
  return `${secs}s`;
}

function formatDateTime(seconds: number): string {
  if (!seconds) return '—';
  return new Date(seconds * 1000).toLocaleString();
}

function formatTime(seconds: number): string {
  if (!seconds) return '—';
  return new Date(seconds * 1000).toLocaleTimeString();
}

function formatDate(seconds: number): string {
  if (!seconds) return '—';
  return new Date(seconds * 1000).toLocaleDateString();
}
