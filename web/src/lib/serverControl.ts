/**
 * 进程级操作（重启 / 关闭）的前端状态机。
 *
 * 后端 `POST /api/admin/system/restart` 只是“接受请求”，真正执行 `execv`
 * 要等 1 秒多；期间页面必须继续可用。所以这里做三件事：
 *
 * 1. 记录重启前的 `started` 标记，用作“服务已经换了一个进程”的判据
 *    （`execv` 会保留 PID，所以 PID 不能当判据）；
 * 2. 每秒轮询 `/api/admin/system/state`，服务在重启窗口内连不上是正常现象；
 * 3. 等 `started` 变化后带 cache buster 重新加载页面，拿到新的前端资源。
 *
 * 状态通过 `useSyncExternalStore` 暴露给 `ServerOverlay`。
 */
import { t } from './i18n';

export type ServerPhase =
  | 'idle'
  | 'restarting'
  | 'ready'
  | 'timeout'
  | 'shutdown'
  | 'stopped';

export interface ServerControlState {
  phase: ServerPhase;
  /** 重启前的进程启动时间，用于判断服务是否已经回来。 */
  baselineStarted: number | null;
  /** 发起时间（毫秒），用于显示已等待秒数。 */
  startedAt: number | null;
  error: string | null;
}

const POLL_INTERVAL_MS = 1000;
const RESTART_TIMEOUT_MS = 90_000;
const SHUTDOWN_TIMEOUT_MS = 30_000;
const RELOAD_DELAY_MS = 900;
/** 先等一会儿，让旧进程真的开始重启，避免第一轮读到旧进程。 */
const INITIAL_WAIT_MS = 1200;

let state: ServerControlState = {
  phase: 'idle',
  baselineStarted: null,
  startedAt: null,
  error: null,
};

const listeners = new Set<() => void>();

function patch(next: Partial<ServerControlState>) {
  state = { ...state, ...next };
  listeners.forEach((listener) => listener());
}

export function getServerControlState(): ServerControlState {
  return state;
}

export function subscribeServerControl(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** 超时 / 关闭后的“手动刷新”，让用户能从遮罩里自己操作。 */
export function reloadPage(): void {
  try {
    const url = new URL(window.location.href);
    url.searchParams.set('_r', Date.now().toString());
    window.location.replace(url.toString());
  } catch {
    window.location.reload();
  }
}

interface RemoteState {
  started: number | null;
  restarting: boolean;
  shuttingDown: boolean;
}

async function readState(): Promise<RemoteState | null> {
  try {
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 2500);
    const res = await fetch('/api/admin/system/state', {
      cache: 'no-store',
      signal: controller.signal,
    });
    window.clearTimeout(timer);
    if (!res.ok) return null;
    const json = await res.json();
    if (!json?.success) return null;
    const started = Number(json.started);
    return {
      started: Number.isFinite(started) ? started : null,
      restarting: !!json.restarting,
      shuttingDown: !!json.shutting_down,
    };
  } catch {
    return null;
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => {
    window.setTimeout(resolve, ms);
  });
}

export async function restartServer(): Promise<boolean> {
  if (state.phase === 'restarting' || state.phase === 'ready') return true;
  patch({ phase: 'restarting', baselineStarted: null, startedAt: Date.now(), error: null });
  try {
    const res = await fetch('/api/admin/system/restart', { method: 'POST' });
    const json = await res.json().catch(() => ({}));
    if (!res.ok || !json?.success) {
      patch({
        phase: 'idle',
        error: String(json?.error || t('admin_system_restart_failed', 'Failed to request restart')),
      });
      return false;
    }
    const started = Number(json.started);
    const baseline = Number.isFinite(started) ? started : null;
    patch({ baselineStarted: baseline });
    void waitForRestart(baseline);
    return true;
  } catch (error) {
    patch({ phase: 'idle', error: String(error) });
    return false;
  }
}

async function waitForRestart(baseline: number | null): Promise<void> {
  const deadline = Date.now() + RESTART_TIMEOUT_MS;
  await sleep(INITIAL_WAIT_MS);

  let reference = baseline;
  while (Date.now() < deadline) {
    const remote = await readState();
    if (remote) {
      if (reference === null) {
        if (!remote.restarting && remote.started !== null) {
          // 拿不到基线时退化为“服务已经不在重启状态”，尽量不误刷。
          patch({ phase: 'ready' });
          window.setTimeout(reloadPage, RELOAD_DELAY_MS);
          return;
        }
        reference = remote.started;
      } else if (remote.started !== null && remote.started !== reference) {
        patch({ phase: 'ready' });
        window.setTimeout(reloadPage, RELOAD_DELAY_MS);
        return;
      }
    }
    await sleep(POLL_INTERVAL_MS);
  }
  patch({ phase: 'timeout' });
}

export async function shutdownServer(): Promise<boolean> {
  if (state.phase === 'shutdown' || state.phase === 'stopped') return true;
  patch({ phase: 'shutdown', startedAt: Date.now(), error: null });
  try {
    const res = await fetch('/api/admin/system/shutdown', { method: 'POST' });
    const json = await res.json().catch(() => ({}));
    if (!res.ok || !json?.success) {
      patch({
        phase: 'idle',
        error: String(json?.error || t('admin_system_shutdown_failed', 'Failed to request shutdown')),
      });
      return false;
    }
    const started = Number(json.started);
    const baseline = Number.isFinite(started) ? started : null;
    void waitForShutdown(baseline);
    return true;
  } catch (error) {
    patch({ phase: 'idle', error: String(error) });
    return false;
  }
}

async function waitForShutdown(baseline: number | null): Promise<void> {
  const deadline = Date.now() + SHUTDOWN_TIMEOUT_MS;
  await sleep(INITIAL_WAIT_MS);
  while (Date.now() < deadline) {
    const remote = await readState();
    if (remote === null) {
      patch({ phase: 'stopped' });
      return;
    }
    if (baseline !== null && remote.started !== null && remote.started !== baseline) {
      // 被 systemd 之类的守护进程重新拉起了：回到正常页面。
      patch({ phase: 'ready' });
      window.setTimeout(reloadPage, RELOAD_DELAY_MS);
      return;
    }
    await sleep(POLL_INTERVAL_MS);
  }
  patch({ phase: 'stopped' });
}
