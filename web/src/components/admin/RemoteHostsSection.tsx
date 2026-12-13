import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { Button, Spinner } from '@heroui/react';
import { t } from '../../lib/i18n';
import { Badge, Card, EmptyState } from './ui';
import type { RemoteHostState } from '../../types';

const POLL_MS = 10_000;

function stateTone(host: RemoteHostState): 'success' | 'danger' | 'muted' | 'accent' {
  if (host.connected) return 'success';
  if (host.state === 'connecting') return 'accent';
  if (host.last_error) return 'danger';
  return 'muted';
}

function formatUptime(value?: number | null): string {
  if (!value || value < 0) return '—';
  const total = Math.floor(value);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  if (hours > 0) return `${hours}h ${minutes}m`;
  if (minutes > 0) return `${minutes}m ${total % 60}s`;
  return `${total}s`;
}

export function RemoteHostsSection({
  onStatus,
}: {
  onStatus: (msg: string, kind?: string) => void;
}): ReactNode {
  const [hosts, setHosts] = useState<RemoteHostState[]>([]);
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const timer = useRef<number | null>(null);

  const apply = (data: { hosts?: RemoteHostState[]; enabled?: boolean }) => {
    if (Array.isArray(data.hosts)) setHosts(data.hosts);
    if (typeof data.enabled === 'boolean') setEnabled(data.enabled);
  };

  const load = useCallback(
    async (silent = false) => {
      if (!silent) setLoading(true);
      try {
        const res = await fetch('/api/admin/remote-hosts');
        const data = await res.json();
        apply(data);
        if (!silent) onStatus('');
      } catch (e) {
        if (!silent) onStatus(String(e), 'err');
      } finally {
        if (!silent) setLoading(false);
      }
    },
    [onStatus],
  );

  useEffect(() => {
    load();
    timer.current = window.setInterval(() => {
      if (document.visibilityState === 'visible') load(true);
    }, POLL_MS);
    return () => {
      if (timer.current) window.clearInterval(timer.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const action = async (hostId: string, kind: 'reconnect' | 'reload') => {
    setBusy(hostId);
    onStatus(
      kind === 'reconnect'
        ? t('admin_remote_reconnecting', '正在重连…')
        : t('admin_remote_reloading', '正在刷新目录…'),
    );
    try {
      const res = await fetch(`/api/admin/remote-hosts/${kind}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: hostId }),
      });
      const data = await res.json();
      apply(data);
      onStatus(
        data.success
          ? kind === 'reconnect'
            ? t('admin_remote_reconnect_ok', '已触发重连')
            : t('admin_remote_reload_ok', '插件目录已刷新')
          : data.error || t('admin_remote_action_failed', '操作失败'),
        data.success ? 'ok' : 'err',
      );
    } catch (e) {
      onStatus(String(e), 'err');
    } finally {
      setBusy(null);
    }
  };

  if (loading && hosts.length === 0) {
    return (
      <div className="flex h-40 items-center justify-center">
        <Spinner />
      </div>
    );
  }

  if (enabled === false) {
    return (
      <div className="mx-auto flex max-w-4xl flex-col gap-3 p-3 sm:p-5">
        <EmptyState
          text={t(
            'admin_remote_not_configured',
            '未配置远程插件宿主。在 config.json 中填写 remote_plugins 后重启即可。',
          )}
        />
      </div>
    );
  }

  return (
    <div className="mx-auto flex max-w-4xl flex-col gap-3 p-3 sm:p-5">
      <div className="flex items-center gap-2">
        <span className="text-xs text-muted">
          {t('admin_remote_hint', '远程插件在另一台机器上运行，通过 TCP 注册工具与命令。')}
        </span>
        <span className="flex-1" />
        <Badge tone="accent">{hosts.filter((h) => h.connected).length}/{hosts.length}</Badge>
        <Button size="sm" variant="secondary" onPress={() => load()} isDisabled={loading}>
          {t('admin_refresh', '刷新')}
        </Button>
      </div>

      {hosts.length === 0 ? (
        <EmptyState text={t('admin_remote_empty', '没有远程插件宿主')} />
      ) : (
        hosts.map((host) => (
          <Card key={host.id} className="flex flex-col gap-3">
            <div className="flex items-start gap-3">
              <span
                className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${
                  host.connected ? 'bg-success' : host.state === 'connecting' ? 'bg-accent' : 'bg-muted'
                }`}
              />
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-mono text-sm font-medium">{host.id}</span>
                  <Badge tone={stateTone(host)}>{host.state}</Badge>
                  {host.latency_ms != null && (
                    <span className="text-[11px] text-muted">{Math.round(host.latency_ms)}ms</span>
                  )}
                  {host.connected && (
                    <span className="text-[11px] text-muted">
                      {t('admin_remote_uptime', '已连接')} {formatUptime(host.uptime)}
                    </span>
                  )}
                </div>
                <div className="truncate text-xs text-muted">
                  {host.host}:{host.port}
                  {host.host_id ? ` · ${host.host_id}` : ''}
                  {` · ${host.plugin_count ?? 0} ${t('admin_remote_plugins', '插件')}`}
                  {` · ${host.tool_count ?? 0} ${t('admin_remote_tools', '工具')}`}
                  {` · ${host.command_count ?? 0} ${t('admin_remote_commands', '命令')}`}
                </div>
                {(host.detail || host.last_error) && (
                  <div className="mt-1 break-all text-[11px] text-muted">
                    {host.detail}
                    {host.last_error ? ` · ${host.last_error}` : ''}
                  </div>
                )}
              </div>
              <div className="flex shrink-0 gap-2">
                <Button
                  size="sm"
                  variant="secondary"
                  isDisabled={busy === host.id}
                  onPress={() => action(host.id, 'reload')}
                >
                  {t('admin_remote_reload', '刷新目录')}
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  isDisabled={busy === host.id}
                  onPress={() => action(host.id, 'reconnect')}
                >
                  {t('admin_remote_reconnect', '重连')}
                </Button>
              </div>
            </div>

            {(host.plugins || []).length > 0 && (
              <div className="flex flex-col gap-1.5 border-t border-separator/60 pt-2">
                {(host.plugins || []).map((plugin) => (
                  <div key={plugin.name} className="flex items-center gap-2 text-xs">
                    <span className={`h-1.5 w-1.5 rounded-full ${plugin.available ? 'bg-success' : 'bg-muted'}`} />
                    <span className="font-mono">{plugin.name}</span>
                    {plugin.remote_name !== plugin.name && (
                      <span className="text-muted">({plugin.remote_name})</span>
                    )}
                    <span className="truncate text-muted">{plugin.description}</span>
                    <span className="flex-1" />
                    <Badge tone="muted">{plugin.tools} {t('admin_remote_tools', '工具')}</Badge>
                    <Badge tone="muted">{plugin.commands} {t('admin_remote_commands', '命令')}</Badge>
                    {plugin.hooks.length > 0 && (
                      <Badge tone="muted">{plugin.hooks.length} {t('admin_remote_hooks', '钩子')}</Badge>
                    )}
                  </div>
                ))}
              </div>
            )}
          </Card>
        ))
      )}
    </div>
  );
}
