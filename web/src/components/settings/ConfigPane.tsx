import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useState,
  type ReactNode,
} from 'react';
import { t } from '../../lib/i18n';
import type { ConfigFileInfo, ConfigGroup } from '../../types';
import { CodeEditor } from './CodeEditor';
import { ConfigForm } from './ConfigForm';
import { ConfigUiPage } from './configui/ConfigUiPage';
import { hasUiContent } from './configui/schema';
import type { ConfigUiSchema } from './configui/types';
import type { PaneHandle } from './GeneralPane';

interface FileState {
  content: string;
  data: unknown;
  editable: boolean;
  format: string;
  hints: Record<string, string>;
  parseError: string | null;
}

export const ConfigPane = forwardRef<
  PaneHandle,
  { mode: 'configs' | 'global'; onStatus: (msg: string, kind?: string) => void }
>(function ConfigPane({ mode, onStatus }, ref): ReactNode {
  const [groups, setGroups] = useState<ConfigGroup[]>([]);
  const [globalFiles, setGlobalFiles] = useState<ConfigFileInfo[]>([]);
  const [currentGroup, setCurrentGroup] = useState<ConfigGroup | null>(null);
  const [currentFile, setCurrentFile] = useState<ConfigFileInfo | null>(null);
  const [original, setOriginal] = useState('');
  const [originalData, setOriginalData] = useState<unknown>(null);
  const [file, setFile] = useState<FileState>({
    content: '',
    data: null,
    editable: false,
    format: 'json',
    hints: {},
    parseError: null,
  });
  const [editorMode, setEditorMode] = useState<'form' | 'source'>('source');
  const [sourceDirty, setSourceDirty] = useState(false);
  const [ui, setUi] = useState<ConfigUiSchema | null>(null);
  const [uiError, setUiError] = useState<string | null>(null);

  const selectFile = useCallback(
    async (f: ConfigFileInfo | null) => {
      setCurrentFile(f);
      setSourceDirty(false);
      if (!f) {
        setUi(null);
        setUiError(null);
        return;
      }
      onStatus(t('settings_loading', 'Loading...'));
      try {
        const res = await fetch('/api/settings/config?path=' + encodeURIComponent(f.path));
        const data = await res.json();
        if (!data.success) {
          onStatus(data.error || 'load failed', 'err');
          return;
        }
        setOriginal(data.content);
        setOriginalData(data.data ? JSON.parse(JSON.stringify(data.data)) : null);
        setFile({
          content: data.content,
          data: data.data,
          editable: !!data.editable,
          format: data.format || 'json',
          hints: data.hints || {},
          parseError: data.parse_error || null,
        });
        setUi(data.ui || null);
        setUiError(data.ui_error || null);
        setEditorMode(data.editable ? 'form' : 'source');
        onStatus(f.path + (data.parse_error ? ' — ' + data.parse_error : ''));
      } catch (e) {
        onStatus(String(e), 'err');
      }
    },
    [onStatus],
  );

  const load = useCallback(async () => {
    onStatus(t('settings_loading', 'Loading...'));
    if (mode === 'configs') {
      try {
        const res = await fetch('/api/settings/plugins');
        const data = await res.json();
        const gs: ConfigGroup[] = data.groups || [];
        setGroups(gs);
        if (gs.length) {
          setCurrentGroup(gs[0]);
          selectFile(gs[0].files[0] || null);
        } else {
          setCurrentGroup(null);
          selectFile(null);
        }
      } catch (e) {
        onStatus(String(e), 'err');
      }
    } else {
      try {
        const res = await fetch('/api/settings/global');
        const data = await res.json();
        const files: ConfigFileInfo[] = data.files || [];
        setGlobalFiles(files);
        selectFile(files[0] || null);
      } catch (e) {
        onStatus(String(e), 'err');
      }
    }
  }, [mode, onStatus, selectFile]);

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode]);

  const switchMode = async (target: 'form' | 'source') => {
    if (target === editorMode) return;
    if (target === 'form' && sourceDirty && currentFile) {
      try {
        const res = await fetch('/api/settings/config/parse', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ path: currentFile.path, content: file.content }),
        });
        const data = await res.json();
        if (!data.success || !data.editable) {
          onStatus(data.parse_error || data.error || 'parse failed', 'err');
          return;
        }
        setFile((prev) => ({
          ...prev,
          data: data.data,
          hints: data.hints || {},
          editable: true,
        }));
        setUi(data.ui || null);
        setUiError(data.ui_error || null);
        setSourceDirty(false);
      } catch (e) {
        onStatus(String(e), 'err');
        return;
      }
    }
    setEditorMode(target);
  };

  useImperativeHandle(ref, () => ({
    save: async () => {
      if (!currentFile) return;
      onStatus(t('settings_saving', 'Saving...'));
      const body: Record<string, unknown> = { path: currentFile.path };
      if (editorMode === 'form') body.data = file.data;
      else body.content = file.content;
      try {
        const res = await fetch('/api/settings/config', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
        const data = await res.json();
        if (!data.success) {
          onStatus(data.error || 'save failed', 'err');
          return;
        }
        await selectFile(currentFile);
        const reload = data.reload || {};
        onStatus(reload.note || t('settings_saved', 'Saved'), reload.ok ? 'ok' : 'err');
      } catch (e) {
        onStatus(String(e), 'err');
      }
    },
    reset: () => {
      if (!currentFile) return;
      if (editorMode === 'form') {
        setFile((prev) => ({
          ...prev,
          data: originalData ? JSON.parse(JSON.stringify(originalData)) : prev.data,
        }));
      } else {
        setFile((prev) => ({ ...prev, content: original }));
        setSourceDirty(false);
      }
      onStatus(t('settings_reset_done', 'Changes discarded'));
    },
  }));

  const files = mode === 'configs' ? currentGroup?.files || [] : globalFiles;

  return (
    <div className="flex h-full min-h-0">
      {mode === 'configs' && (
        <aside className="hidden w-48 shrink-0 flex-col border-r border-separator py-3 md:flex">
          <div className="px-3 pb-2 text-[11px] font-semibold uppercase tracking-wide text-muted">
            {t('settings_plugins', 'Plugins')}
          </div>
          <div className="flex-1 overflow-y-auto px-2">
            {groups.map((g) => (
              <button
                key={g.id}
                type="button"
                className={`mb-0.5 flex w-full items-center gap-2 rounded-xl px-2.5 py-1.5 text-left text-sm transition-all ${
                  currentGroup?.id === g.id
                    ? 'bg-accent-soft text-accent-soft-foreground shadow-sm shadow-accent/10'
                    : 'text-muted hover:bg-surface-hover'
                }`}
                onClick={() => {
                  setCurrentGroup(g);
                  selectFile(g.files[0] || null);
                }}
              >
                <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${g.loaded ? 'bg-success' : 'bg-muted'}`} />
                <span className="truncate">{g.name}</span>
                {g.custom_ui && (
                  <span className="ml-auto shrink-0 text-[10px] text-accent" title={t('settings_custom_ui', '自定义界面')}>
                    ✦
                  </span>
                )}
              </button>
            ))}
          </div>
        </aside>
      )}

      <div className="flex min-w-0 flex-1 flex-col">
        {mode === 'configs' && (
          <div className="border-b border-separator px-3 py-2 md:hidden">
            <select
              className="w-full rounded-lg border border-border bg-field px-3 py-2 text-sm outline-none focus:border-accent"
              value={currentGroup?.id || ''}
              onChange={(e) => {
                const next = groups.find((g) => g.id === e.target.value);
                if (!next) return;
                setCurrentGroup(next);
                selectFile(next.files[0] || null);
              }}
            >
              <option value="">{t('settings_plugins', 'Plugins')}</option>
              {groups.map((g) => (
                <option key={g.id} value={g.id}>
                  {g.name}
                </option>
              ))}
            </select>
          </div>
        )}
        <div className="flex items-center gap-2 border-b border-separator px-3 py-2.5 sm:px-4">
          <div className="flex min-w-0 flex-1 flex-wrap gap-1">
            {files.map((f) => (
              <button
                key={f.path}
                type="button"
                className={`rounded-lg px-2.5 py-1 text-xs transition ${
                  currentFile?.path === f.path ? 'bg-accent text-accent-foreground' : 'text-muted hover:bg-surface-hover'
                }`}
                onClick={() => selectFile(f)}
              >
                {f.name}
              </button>
            ))}
          </div>
          {currentFile && ui && hasUiContent(ui) && (
            <span className="shrink-0 rounded-full bg-accent-soft px-2 py-0.5 text-[10px] font-medium text-accent-soft-foreground">
              {t('settings_custom_ui', '自定义界面')}
            </span>
          )}
          {currentFile && (
            <div className="flex shrink-0 gap-1 rounded-lg border border-border p-0.5">
              {(['form', 'source'] as const).map((m) => (
                <button
                  key={m}
                  type="button"
                  className={`rounded-md px-2.5 py-1 text-xs transition ${
                    editorMode === m ? 'bg-accent text-accent-foreground' : 'text-muted hover:bg-surface-hover'
                  }`}
                  onClick={() => switchMode(m)}
                >
                  {m === 'form' ? t('settings_mode_form', 'Form') : t('settings_mode_source', 'Source')}
                </button>
              ))}
            </div>
          )}
        </div>

        <div className="min-h-0 flex-1 overflow-auto p-4">
          {!currentFile ? (
            <div className="flex h-full items-center justify-center text-sm text-muted">
              {t('settings_empty', 'Select a plugin configuration to edit')}
            </div>
          ) : editorMode === 'source' || !file.editable ? (
            <CodeEditor value={file.content} format={file.format} onChange={(v) => {
              setFile((prev) => ({ ...prev, content: v }));
              setSourceDirty(true);
            }} />
          ) : ui && hasUiContent(ui) ? (
            <ConfigUiPage
              key={currentFile.path}
              schema={ui}
              data={file.data}
              hints={file.hints}
              title={currentGroup?.name || currentFile.name}
              onChange={(d) => setFile((prev) => ({ ...prev, data: d }))}
            />
          ) : (
            <>
              {uiError && (
                <div className="mb-3 rounded-lg border border-border bg-surface px-3 py-2 text-xs text-warning">
                  {uiError}
                </div>
              )}
              <ConfigForm
                data={file.data}
                hints={file.hints}
                onChange={(d) => setFile((prev) => ({ ...prev, data: d }))}
              />
            </>
          )}
        </div>
      </div>
    </div>
  );
});
