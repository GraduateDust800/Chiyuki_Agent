import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';
import { Button, Spinner } from '@heroui/react';
import { t } from '../../lib/i18n';
import { Badge, EmptyState, Toggle } from './ui';
import type { PluginState } from '../../types';

export function PluginsSection({
  onStatus,
}: {
  onStatus: (msg: string, kind?: string) => void;
}): ReactNode {
  const [plugins, setPlugins] = useState<PluginState[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [query, setQuery] = useState('');

  const apply = (data: { plugins?: PluginState[] }) => {
    if (Array.isArray(data.plugins)) setPlugins(data.plugins);
  };

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetch('/api/settings/plugins/manage');
      const data = await res.json();
      apply(data);
      onStatus('');
    } catch (e) {
      onStatus(String(e), 'err');
    } finally {
      setLoading(false);
    }
  }, [onStatus]);

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const setEnabled = async (name: string, enabled: boolean) => {
    setBusy(name);
    onStatus(t('settings_plugin_applying', '应用中...'));
    try {
      const res = await fetch('/api/settings/plugins/manage', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, enabled }),
      });
      const data = await res.json();
      apply(data);
      onStatus(
        data.success
          ? enabled
            ? t('settings_plugin_enabled', '已启用')
            : t('settings_plugin_disabled', '已禁用')
          : data.error || t('settings_plugin_apply_failed', '操作失败'),
        data.success ? 'ok' : 'err',
      );
    } catch (e) {
      onStatus(String(e), 'err');
    } finally {
      setBusy(null);
    }
  };

  const reload = async (name: string) => {
    setBusy(name);
    onStatus(t('settings_plugin_reloading', '重载中...'));
    try {
      const res = await fetch('/api/settings/plugins/reload', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name }),
      });
      const data = await res.json();
      apply(data);
      onStatus(
        data.success ? t('settings_plugin_reloaded', '已重载') : data.error || t('settings_plugin_reload_failed', '重载失败'),
        data.success ? 'ok' : 'err',
      );
    } catch (e) {
      onStatus(String(e), 'err');
    } finally {
      setBusy(null);
    }
  };

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return plugins;
    return plugins.filter(
      (p) => p.name.toLowerCase().includes(q) || (p.description || '').toLowerCase().includes(q),
    );
  }, [plugins, query]);

  const enabledCount = plugins.filter((p) => p.enabled).length;

  return (
    <div className="mx-auto flex max-w-4xl flex-col gap-3 p-3 sm:p-5">
      <div className="flex items-center gap-2">
        <input
          className="min-w-0 flex-1 rounded-lg border border-border bg-field px-3 py-2 text-sm outline-none focus:border-accent"
          value={query}
          placeholder={t('admin_plugin_search', '搜索插件…')}
          onChange={(e) => setQuery(e.target.value)}
        />
        <Badge tone="accent">
          {enabledCount}/{plugins.length}
        </Badge>
        <Button size="sm" variant="secondary" onPress={load} isDisabled={loading}>
          {t('admin_refresh', '刷新')}
        </Button>
      </div>

      {loading && plugins.length === 0 ? (
        <div className="flex h-40 items-center justify-center">
          <Spinner />
        </div>
      ) : filtered.length === 0 ? (
        <EmptyState text={t('settings_no_plugins', '没有可用插件')} />
      ) : (
        <div className="flex flex-col gap-2">
          {filtered.map((p) => (
            <div key={p.name} className="flex items-center gap-3 rounded-2xl border border-border bg-surface p-3">
              <span className={`h-2 w-2 shrink-0 rounded-full ${p.enabled ? 'bg-success' : 'bg-muted'}`} />
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <span className="truncate font-mono text-sm font-medium">{p.name}</span>
                  {p.locked && <Badge tone="muted">{t('settings_plugin_locked', '受保护')}</Badge>}
                  {p.origin === 'remote' && (
                    <Badge tone={p.available === false ? 'danger' : 'accent'}>
                      {p.available === false
                        ? t('settings_plugin_remote_offline', '远程 · 离线')
                        : `${t('settings_plugin_remote', '远程')} · ${p.remote_host || ''}`}
                    </Badge>
                  )}
                </div>
                <div className="truncate text-xs text-muted">{p.description || '—'}</div>
              </div>
              <Button
                size="sm"
                variant="secondary"
                isDisabled={p.locked || busy === p.name}
                onPress={() => reload(p.name)}
              >
                {t('settings_plugin_reload', '重载')}
              </Button>
              <Toggle
                checked={p.enabled}
                onChange={(v) => !p.locked && busy !== p.name && setEnabled(p.name, v)}
              />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
