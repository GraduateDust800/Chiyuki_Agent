import { useEffect, useState, type ReactNode } from 'react';
import { Button, Switch } from '@heroui/react';
import { t } from '../../lib/i18n';
import type { PluginState } from '../../types';

export function PluginsPane({ onStatus }: { onStatus: (msg: string, kind?: string) => void }): ReactNode {
  const [plugins, setPlugins] = useState<PluginState[]>([]);

  const load = async () => {
    onStatus(t('settings_loading', 'Loading...'));
    try {
      const res = await fetch('/api/settings/plugins/manage');
      const data = await res.json();
      setPlugins(data.plugins || []);
      onStatus('');
    } catch (e) {
      onStatus(String(e), 'err');
    }
  };

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const setEnabled = async (name: string, enabled: boolean) => {
    onStatus(t('settings_plugin_applying', 'Applying...'));
    try {
      const res = await fetch('/api/settings/plugins/manage', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, enabled }),
      });
      const data = await res.json();
      if (data.plugins) setPlugins(data.plugins);
      onStatus(
        data.success
          ? enabled
            ? t('settings_plugin_enabled', 'Enabled')
            : t('settings_plugin_disabled', 'Disabled')
          : data.error || t('settings_plugin_apply_failed', 'Operation failed'),
        data.success ? 'ok' : 'err',
      );
    } catch (e) {
      onStatus(String(e), 'err');
    }
  };

  const reload = async (name: string) => {
    onStatus(t('settings_plugin_reloading', 'Reloading...'));
    try {
      const res = await fetch('/api/settings/plugins/reload', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name }),
      });
      const data = await res.json();
      if (data.plugins) setPlugins(data.plugins);
      onStatus(
        data.success ? t('settings_plugin_reloaded', 'Reloaded') : data.error || t('settings_plugin_reload_failed', 'Reload failed'),
        data.success ? 'ok' : 'err',
      );
    } catch (e) {
      onStatus(String(e), 'err');
    }
  };

  return (
    <div className="mx-auto flex max-w-3xl flex-col gap-3 p-3 sm:p-5">
      <div className="text-sm font-semibold">{t('settings_plugins_title', 'Plugin Management')}</div>
      {plugins.length === 0 ? (
        <div className="rounded-xl border border-border p-6 text-center text-sm text-muted">
          {t('settings_no_plugins', 'No plugins available')}
        </div>
      ) : (
        plugins.map((p) => (
          <div key={p.name} className="flex items-center gap-3 rounded-xl border border-border bg-surface p-3">
            <div className="min-w-0 flex-1">
              <div className="text-sm font-medium">{p.name}</div>
              <div className="truncate text-xs text-muted">{p.description}</div>
            </div>
            {p.locked && (
              <span className="rounded-full bg-default px-2 py-0.5 text-[11px] text-muted">
                {t('settings_plugin_locked', 'Protected')}
              </span>
            )}
            <Switch isSelected={p.enabled} isDisabled={p.locked} size="sm" onChange={(v) => setEnabled(p.name, v)}>
              <Switch.Content>
                <Switch.Control>
                  <Switch.Thumb />
                </Switch.Control>
              </Switch.Content>
            </Switch>
            <Button size="sm" variant="secondary" isDisabled={p.locked} onPress={() => reload(p.name)}>
              {t('settings_plugin_reload', 'Reload')}
            </Button>
          </div>
        ))
      )}
    </div>
  );
}
