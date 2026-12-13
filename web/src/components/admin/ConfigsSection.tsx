import { useRef, useState, type ReactNode } from 'react';
import { Button } from '@heroui/react';
import { t } from '../../lib/i18n';
import { ConfigPane } from '../settings/ConfigPane';
import type { PaneHandle } from '../settings/GeneralPane';

type Mode = 'configs' | 'global';

export function ConfigsSection({
  onStatus,
}: {
  onStatus: (msg: string, kind?: string) => void;
}): ReactNode {
  const [mode, setMode] = useState<Mode>('global');
  const paneRef = useRef<PaneHandle>(null);

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex flex-wrap items-center gap-2 border-b border-separator px-3 py-2.5 sm:px-5">
        <div className="flex gap-1 rounded-lg border border-border p-1">
          {(['global', 'configs'] as Mode[]).map((m) => (
            <button
              key={m}
              type="button"
              className={`rounded-md px-3 py-1.5 text-xs transition ${
                mode === m ? 'bg-accent text-accent-foreground' : 'text-muted hover:bg-surface-hover'
              }`}
              onClick={() => setMode(m)}
            >
              {m === 'global'
                ? t('settings_nav_global', '全局配置')
                : t('settings_nav_configs', '插件配置')}
            </button>
          ))}
        </div>
        <span className="hidden text-xs text-muted sm:inline">
          {mode === 'global'
            ? t('admin_config_global_hint', '核心配置与自定义样式 / 脚本')
            : t('settings_empty', '选择一个插件配置进行编辑')}
        </span>
        <div className="ml-auto flex gap-2">
          <Button size="sm" variant="secondary" onPress={() => paneRef.current?.reset()}>
            {t('settings_reset', '重置')}
          </Button>
          <Button size="sm" onPress={() => paneRef.current?.save()}>
            {t('settings_save', '保存并重载')}
          </Button>
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-hidden">
        <ConfigPane key={mode} ref={paneRef} mode={mode} onStatus={onStatus} />
      </div>
    </div>
  );
}
