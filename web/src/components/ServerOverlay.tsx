import { useEffect, useState, useSyncExternalStore, type ReactNode } from 'react';
import { t } from '../lib/i18n';
import {
  getServerControlState,
  reloadPage,
  subscribeServerControl,
} from '../lib/serverControl';

/**
 * 重启 / 关闭程序时盖住整个界面的等待层。
 *
 * 后端重启期间静态资源仍然可用（页面本身不需要服务端），所以遮罩可以
 * 一直渲染；服务恢复后由 `serverControl` 自动带 cache buster 刷新。
 */
export function ServerOverlay(): ReactNode {
  const state = useSyncExternalStore(
    subscribeServerControl,
    getServerControlState,
    getServerControlState,
  );
  const [elapsed, setElapsed] = useState(0);

  useEffect(() => {
    if (state.phase === 'idle') {
      setElapsed(0);
      return;
    }
    const started = state.startedAt || Date.now();
    const tick = () => setElapsed(Math.max(0, Math.floor((Date.now() - started) / 1000)));
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, [state.phase, state.startedAt]);

  if (state.phase === 'idle') return null;

  const copy = overlayCopy(state.phase);
  const showSpinner = state.phase === 'restarting' || state.phase === 'shutdown';
  const showReload = state.phase === 'timeout' || state.phase === 'stopped';

  return (
    <div className="fixed inset-0 z-[200] flex items-center justify-center bg-background/80 p-6 backdrop-blur-md">
      <div className="animate-rise flex w-full max-w-md flex-col items-center gap-4 rounded-2xl border border-border bg-surface p-8 text-center shadow-[var(--overlay-shadow)]">
        <div
          className={`flex h-14 w-14 items-center justify-center rounded-2xl ${
            state.phase === 'timeout'
              ? 'bg-danger-soft text-danger'
              : state.phase === 'stopped'
                ? 'bg-default text-muted'
                : 'bg-accent-soft text-accent'
          }`}
        >
          {showSpinner ? (
            <svg
              className="animate-spin"
              width="26"
              height="26"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2.5"
            >
              <path d="M21 12a9 9 0 11-6.219-8.56" strokeLinecap="round" />
            </svg>
          ) : (
            <PowerIcon />
          )}
        </div>

        <div className="flex flex-col gap-1.5">
          <h2 className="text-base font-semibold">{copy.title}</h2>
          <p className="text-sm leading-relaxed text-muted">{copy.description}</p>
          {state.phase !== 'stopped' && (
            <p className="text-[11px] tabular-nums text-muted/80">
              {t('restart_wait_elapsed', '已等待 {sec} 秒').replace('{sec}', String(elapsed))}
            </p>
          )}
        </div>

        {state.phase === 'timeout' && (
          <div className="w-full rounded-xl border border-danger/30 bg-danger-soft px-3 py-2 text-left text-xs leading-relaxed text-danger">
            {t(
              'restart_wait_timeout_hint',
              '如果终端里出现启动错误，请先修复配置再重启；也可以点下面的按钮手动刷新。',
            )}
          </div>
        )}

        {showReload && (
          <button
            type="button"
            className="rounded-xl bg-accent px-4 py-2 text-sm font-medium text-accent-foreground transition hover:opacity-90 active:scale-[0.98]"
            onClick={reloadPage}
          >
            {t('restart_wait_reload', '手动刷新')}
          </button>
        )}

        {state.error && (
          <p className="text-xs text-danger">{state.error}</p>
        )}
      </div>
    </div>
  );
}

function overlayCopy(phase: string): { title: string; description: string } {
  switch (phase) {
    case 'ready':
      return {
        title: t('restart_wait_ready', '服务已恢复，正在刷新页面…'),
        description: t(
          'restart_wait_ready_desc',
          '新的进程已经启动，页面会立即重新加载以获取最新资源。',
        ),
      };
    case 'timeout':
      return {
        title: t('restart_wait_timeout', '等待重启超时'),
        description: t(
          'restart_wait_timeout_desc',
          '服务可能没有成功启动。请回到启动程序的终端查看错误日志。',
        ),
      };
    case 'shutdown':
      return {
        title: t('restart_wait_shutdown_title', '正在停止程序…'),
        description: t(
          'restart_wait_shutdown_desc',
          '正在结束进行中的任务并关闭进程。',
        ),
      };
    case 'stopped':
      return {
        title: t('restart_wait_stopped_title', '程序已关闭'),
        description: t(
          'restart_wait_stopped_desc',
          '如果程序由 systemd 等守护进程托管，它可能会被自动拉起；否则需要手动重新启动。',
        ),
      };
    default:
      return {
        title: t('restart_wait_title', '正在重启程序…'),
        description: t(
          'restart_wait_desc',
          '服务恢复后页面会自动刷新，请稍候。',
        ),
      };
  }
}

function PowerIcon(): ReactNode {
  return (
    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
      <path d="M18.36 6.64a9 9 0 11-12.73 0" />
      <line x1="12" y1="2" x2="12" y2="12" />
    </svg>
  );
}
