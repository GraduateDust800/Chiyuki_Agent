import { useRef, useState, type ReactNode } from 'react';
import { Button, Modal } from '@heroui/react';
import { t } from '../../lib/i18n';
import { getThemeMode, setThemeMode, type ThemeMode } from '../../lib/theme';
import { GeneralPane, type PaneHandle } from './GeneralPane';
import { PluginsPane } from './PluginsPane';
import { ConfigPane } from './ConfigPane';
import { MemoryPane } from './MemoryPane';

type Section = 'general' | 'plugins' | 'configs' | 'global' | 'memory';

const SECTIONS: { id: Section; key: string; fallback: string }[] = [
  { id: 'general', key: 'settings_nav_general', fallback: 'General' },
  { id: 'plugins', key: 'settings_nav_plugins', fallback: 'Plugins' },
  { id: 'configs', key: 'settings_nav_configs', fallback: 'Plugin Configs' },
  { id: 'global', key: 'settings_nav_global', fallback: 'Global Configs' },
  { id: 'memory', key: 'settings_nav_memory', fallback: 'Memory' },
];

export function SettingsModal({ open, onClose }: { open: boolean; onClose: () => void }): ReactNode {
  const [section, setSection] = useState<Section>('general');
  const [status, setStatus] = useState<{ msg: string; kind?: string }>({ msg: '' });
  const [theme, setTheme] = useState<ThemeMode>(() => getThemeMode());

  const generalRef = useRef<PaneHandle>(null);
  const configsRef = useRef<PaneHandle>(null);
  const globalRef = useRef<PaneHandle>(null);

  const onStatus = (msg: string, kind?: string) => setStatus({ msg, kind });
  const canSave = section === 'general' || section === 'configs' || section === 'global';

  const save = () => {
    if (section === 'general') generalRef.current?.save();
    else if (section === 'configs') configsRef.current?.save();
    else if (section === 'global') globalRef.current?.save();
  };

  const reset = () => {
    if (section === 'general') generalRef.current?.reset();
    else if (section === 'configs') configsRef.current?.reset();
    else if (section === 'global') globalRef.current?.reset();
  };

  const pickTheme = (mode: ThemeMode) => {
    setTheme(mode);
    setThemeMode(mode);
  };

  return (
    <Modal isOpen={open} onOpenChange={(o) => !o && onClose()}>
      <Modal.Backdrop variant="blur">
        <Modal.Container size="cover">
          <Modal.Dialog className="flex h-[90vh] max-h-[860px] flex-col p-0">
            <Modal.Header className="border-b border-separator px-5 py-3">
              <Modal.Heading>{t('settings_title', 'Settings')}</Modal.Heading>
            </Modal.Header>

            <div className="flex min-h-0 flex-1">
              <aside className="flex w-44 shrink-0 flex-col gap-1 border-r border-separator p-3">
                {SECTIONS.map((s) => (
                  <button
                    key={s.id}
                    type="button"
                    className={`rounded-xl px-3 py-2 text-left text-sm transition-all ${
                      section === s.id
                        ? 'bg-accent-soft text-accent-soft-foreground shadow-sm shadow-accent/10'
                        : 'text-muted hover:bg-surface-hover'
                    }`}
                    onClick={() => {
                      setSection(s.id);
                      setStatus({ msg: '' });
                    }}
                  >
                    {t(s.key, s.fallback)}
                  </button>
                ))}
              </aside>

              <div key={section} className="animate-rise min-h-0 flex-1 overflow-auto">
                {section === 'general' && <GeneralPane ref={generalRef} onStatus={onStatus} />}
                {section === 'plugins' && <PluginsPane onStatus={onStatus} />}
                {section === 'configs' && <ConfigPane key="configs" ref={configsRef} mode="configs" onStatus={onStatus} />}
                {section === 'global' && <ConfigPane key="global" ref={globalRef} mode="global" onStatus={onStatus} />}
                {section === 'memory' && <MemoryPane onStatus={onStatus} />}
              </div>
            </div>

            <div className="flex items-center justify-between gap-3 border-t border-separator px-5 py-3">
              <div className="flex items-center gap-3">
                <span className="text-xs text-muted">{t('settings_theme', 'Theme')}</span>
                <div className="flex gap-1 rounded-lg border border-border p-0.5">
                  {(['system', 'light', 'dark'] as ThemeMode[]).map((mode) => (
                    <button
                      key={mode}
                      type="button"
                      className={`rounded-md px-2.5 py-1 text-xs transition ${
                        theme === mode ? 'bg-accent text-accent-foreground' : 'text-muted hover:bg-surface-hover'
                      }`}
                      onClick={() => pickTheme(mode)}
                    >
                      {mode === 'system'
                        ? t('theme_system', 'System')
                        : mode === 'light'
                          ? t('theme_light', 'Light')
                          : t('theme_dark', 'Dark')}
                    </button>
                  ))}
                </div>
                {status.msg && (
                  <span
                    className={`text-xs ${
                      status.kind === 'err' ? 'text-danger' : status.kind === 'ok' ? 'text-success' : 'text-muted'
                    }`}
                  >
                    {status.msg}
                  </span>
                )}
              </div>
              <div className="flex items-center gap-2">
                {canSave && (
                  <>
                    <Button variant="secondary" onPress={reset}>
                      {t('settings_reset', 'Reset')}
                    </Button>
                    <Button onPress={save}>{t('settings_save', 'Save & Reload')}</Button>
                  </>
                )}
              </div>
            </div>
          </Modal.Dialog>
        </Modal.Container>
      </Modal.Backdrop>
    </Modal>
  );
}
