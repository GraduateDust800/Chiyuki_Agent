import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { Button, Spinner } from '@heroui/react';
import { t } from '../../lib/i18n';
import { confirmDialog } from '../../lib/confirm';
import { AdminModal, Badge, Card, EmptyState, Field, TextArea, TextInput, Toggle } from './ui';
import { socket } from '../../lib/socket';
import type { ConfigProfileOptions, ModeInfo } from '../../types';

type ToolMode = 'all' | 'none' | 'custom';

interface Draft {
  id?: string;
  name: string;
  description: string;
  prompt: string;
  allPlugins: boolean;
  plugins: string[];
  excludedPlugins: string[];
  toolMode: ToolMode;
  tools: string[];
  aliases: string;
}

const EMPTY_OPTIONS: ConfigProfileOptions = { personas: [], plugins: [], tools: [] };

function summaryCount(list: string[], all: boolean, noneLabel: string, allLabel: string, countLabel: string): string {
  if (all) return allLabel;
  if (!list.length) return noneLabel;
  return countLabel.replace('{n}', String(list.length));
}

function toggleItem(list: string[], value: string): string[] {
  return list.includes(value) ? list.filter((x) => x !== value) : [...list, value];
}

export function ModesSection({
  onStatus,
}: {
  onStatus: (msg: string, kind?: string) => void;
}): ReactNode {
  const [modes, setModes] = useState<ModeInfo[]>([]);
  const [defaultModeId, setDefaultModeId] = useState('build');
  const [options, setOptions] = useState<ConfigProfileOptions>(EMPTY_OPTIONS);
  const [loading, setLoading] = useState(true);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [mRes, oRes] = await Promise.all([
        fetch('/api/admin/modes'),
        fetch('/api/admin/profile-options'),
      ]);
      const mData = await mRes.json();
      const oData = await oRes.json();
      if (mData.success) {
        setModes(mData.modes || []);
        setDefaultModeId(mData.default_mode_id || 'build');
        onStatus('');
      } else {
        onStatus(mData.error || 'load failed', 'err');
      }
      if (oData.success) {
        setOptions({
          personas: oData.personas || [],
          plugins: oData.plugins || [],
          tools: oData.tools || [],
        });
      }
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

  // Plugins can add/remove modes while this panel is open; keep the admin
  // list in sync with the same live event the composer selector consumes.
  useEffect(() => {
    const onModesUpdated = (data: { modes?: ModeInfo[]; default_mode_id?: string }) => {
      if (Array.isArray(data?.modes)) {
        setModes(data.modes);
        if (data.default_mode_id) setDefaultModeId(data.default_mode_id);
      }
    };
    socket.on('modes:updated', onModesUpdated);
    return () => {
      socket.off('modes:updated', onModesUpdated);
    };
  }, []);

  const openNew = () => {
    setDraft({
      name: '',
      description: '',
      prompt: '',
      allPlugins: true,
      plugins: [],
      excludedPlugins: [],
      toolMode: 'all',
      tools: [],
      aliases: '',
    });
  };

  const openEdit = (mode: ModeInfo) => {
    const allPlugins = mode.plugins.includes('*');
    setDraft({
      id: mode.id,
      name: mode.name,
      description: mode.description,
      prompt: mode.prompt,
      allPlugins,
      plugins: allPlugins ? [] : mode.plugins.filter((x) => x !== '*'),
      excludedPlugins: [...mode.excluded_plugins],
      toolMode: mode.tools === null ? 'all' : mode.tools.length === 0 ? 'none' : 'custom',
      tools: mode.tools || [],
      aliases: mode.aliases.join(', '),
    });
  };

  const save = async () => {
    if (!draft) return;
    if (!draft.name.trim()) {
      onStatus(t('admin_mode_name_required', '模式名称不能为空'), 'err');
      return;
    }
    setSaving(true);
    try {
      const payload = {
        id: draft.id,
        name: draft.name.trim(),
        description: draft.description,
        prompt: draft.prompt,
        plugins: draft.allPlugins ? ['*'] : draft.plugins,
        excluded_plugins: draft.excludedPlugins,
        tools: draft.toolMode === 'all' ? null : draft.toolMode === 'none' ? [] : draft.tools,
        aliases: draft.aliases
          .split(/[,，\s]+/)
          .map((x) => x.trim())
          .filter(Boolean),
      };
      const res = await fetch('/api/admin/modes', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (data.success) {
        setModes(data.modes || []);
        setDefaultModeId(data.default_mode_id || 'build');
        setDraft(null);
        onStatus(t('admin_mode_saved', '已保存'), 'ok');
      } else {
        onStatus(data.error || 'save failed', 'err');
      }
    } catch (e) {
      onStatus(String(e), 'err');
    } finally {
      setSaving(false);
    }
  };

  const remove = async (mode: ModeInfo) => {
    const ok = await confirmDialog({
      title: mode.builtin
        ? t('admin_mode_reset', '恢复默认')
        : t('admin_mode_delete', '删除模式'),
      description: mode.builtin
        ? t('admin_mode_reset_confirm', '恢复内置模式「{name}」的默认工具与插件集合？').replace('{name}', mode.name)
        : t('admin_mode_delete_confirm', '删除模式「{name}」？').replace('{name}', mode.name),
      confirmLabel: mode.builtin
        ? t('admin_mode_reset', '恢复默认')
        : t('settings_memory_delete', '删除'),
      danger: true,
    });
    if (!ok) return;
    try {
      const res = await fetch('/api/admin/modes/' + encodeURIComponent(mode.id), { method: 'DELETE' });
      const data = await res.json();
      if (data.success) {
        setModes(data.modes || []);
        setDefaultModeId(data.default_mode_id || 'build');
        onStatus(t('admin_mode_deleted', '已更新'), 'ok');
      } else {
        onStatus(data.error || 'delete failed', 'err');
      }
    } catch (e) {
      onStatus(String(e), 'err');
    }
  };

  const saveDefault = async (modeId: string) => {
    try {
      const res = await fetch('/api/admin/modes/default', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: modeId }),
      });
      const data = await res.json();
      if (data.success) {
        setModes(data.modes || []);
        setDefaultModeId(data.default_mode_id || modeId);
        onStatus(t('admin_mode_default_saved', '默认模式已更新'), 'ok');
      } else {
        onStatus(data.error || 'save failed', 'err');
      }
    } catch (e) {
      onStatus(String(e), 'err');
    }
  };

  const pluginSummary = (mode: ModeInfo) =>
    summaryCount(
      mode.plugins,
      mode.plugins.includes('*'),
      t('admin_profile_summary_no_plugins', '无插件'),
      mode.excluded_plugins.length
        ? t('admin_mode_plugins_all_except', '全部插件（排除 {n} 个）').replace('{n}', String(mode.excluded_plugins.length))
        : t('admin_profile_summary_all_plugins', '全部插件'),
      t('admin_profile_summary_plugin_count', '{n} 个插件'),
    );

  const toolSummary = (mode: ModeInfo) =>
    summaryCount(
      mode.tools || [],
      mode.tools === null,
      t('admin_profile_summary_no_tools', '无工具'),
      t('admin_profile_summary_all_tools', '全部工具'),
      t('admin_profile_summary_tool_count', '{n} 个工具'),
    );

  const sourceLabel = (mode: ModeInfo) => {
    if (mode.source === 'plugin') return t('admin_mode_source_plugin', '插件提供');
    if (mode.source === 'user') return mode.builtin
      ? t('admin_mode_source_override', '已覆盖内置')
      : t('admin_mode_source_user', '自定义');
    return t('admin_mode_source_builtin', '内置');
  };

  const selectClass =
    'w-full rounded-lg border border-border bg-field px-3 py-2 text-sm outline-none focus:border-accent';

  return (
    <div className="mx-auto flex max-w-4xl flex-col gap-4 p-3 sm:p-5">
      <div className="flex flex-col items-start gap-2 sm:flex-row sm:items-center sm:justify-between sm:gap-3">
        <p className="min-w-0 text-xs text-muted">
          {t('admin_mode_hint', '模式决定每个会话可用的函数工具与插件集合。内置 Build / Plan；插件注册的模式会实时出现在这里和聊天框左下角。')}
        </p>
        <Button size="sm" onPress={openNew}>
          {t('admin_mode_new', '新建模式')}
        </Button>
      </div>

      <Card
        title={t('admin_mode_default_title', '默认模式')}
        description={t('admin_mode_default_hint', '新建会话时使用的模式；已有会话各自保留自己的选择。')}
      >
        <div className="flex items-center gap-2">
          <select
            className={`${selectClass} max-w-xs`}
            value={defaultModeId}
            onChange={(e) => saveDefault(e.target.value)}
          >
            {modes.map((mode) => (
              <option key={mode.id} value={mode.id}>
                {mode.name} ({mode.id})
              </option>
            ))}
          </select>
        </div>
      </Card>

      {loading && modes.length === 0 ? (
        <div className="flex h-40 items-center justify-center">
          <Spinner />
        </div>
      ) : modes.length === 0 ? (
        <EmptyState text={t('admin_mode_empty', '暂无模式')} />
      ) : (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          {modes.map((mode) => (
            <div key={mode.id} className="flex flex-col gap-2 rounded-2xl border border-border bg-surface p-4">
              <div className="flex items-center gap-2">
                <span className="truncate font-semibold">{mode.name}</span>
                <span className="shrink-0 font-mono text-[11px] text-muted">{mode.id}</span>
                <Badge tone={mode.source === 'plugin' ? 'accent' : mode.source === 'user' ? 'success' : 'muted'}>
                  {sourceLabel(mode)}
                </Badge>
              </div>
              <p className="line-clamp-2 text-[11px] text-muted">{mode.description || '—'}</p>
              <div className="flex flex-wrap gap-1.5">
                <Badge tone="default">{pluginSummary(mode)}</Badge>
                <Badge tone="default">{toolSummary(mode)}</Badge>
              </div>
              {mode.source === 'plugin' ? (
                <p className="text-[11px] text-muted">{t('admin_mode_plugin_note', '该模式由插件注册，随插件启用/停用实时出现或消失。')}</p>
              ) : (
                <div className="mt-auto flex justify-end gap-1 pt-1">
                  <Button size="sm" variant="secondary" onPress={() => openEdit(mode)}>
                    {t('admin_edit', '编辑')}
                  </Button>
                  {mode.source === 'user' && (
                    <Button size="sm" variant="danger-soft" onPress={() => remove(mode)}>
                      {mode.builtin ? t('admin_mode_reset', '恢复默认') : t('settings_memory_delete', '删除')}
                    </Button>
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      <AdminModal
        open={!!draft}
        title={draft?.id ? t('admin_mode_edit', '编辑模式') : t('admin_mode_new', '新建模式')}
        onClose={() => setDraft(null)}
        footer={
          <>
            <Button variant="secondary" onPress={() => setDraft(null)}>
              {t('btn_cancel', '取消')}
            </Button>
            <Button onPress={save} isDisabled={saving}>
              {t('settings_save', '保存')}
            </Button>
          </>
        }
      >
        {draft && (
          <div className="flex flex-col gap-4">
            <Field label={t('admin_mode_name', '模式名称')}>
              <TextInput
                value={draft.name}
                onChange={(v) => setDraft({ ...draft, name: v })}
                placeholder="Research"
              />
            </Field>

            <Field
              label={t('admin_mode_id', '模式 ID')}
              hint={t('admin_mode_id_hint', '用于 /mode 和插件引用；留空时根据名称自动生成。')}
            >
              <TextInput
                value={draft.id || ''}
                onChange={(v) => setDraft({ ...draft, id: v })}
                placeholder="research"
                mono
              />
            </Field>

            <Field label={t('admin_mode_description', '描述')}>
              <TextInput
                value={draft.description}
                onChange={(v) => setDraft({ ...draft, description: v })}
                placeholder={t('admin_mode_description_placeholder', '显示在模式选择器中的一句话说明')}
              />
            </Field>

            <Field label={t('admin_mode_aliases', '别名')} hint={t('admin_mode_aliases_hint', '逗号分隔，/mode 也可以用别名切换。')}>
              <TextInput value={draft.aliases} onChange={(v) => setDraft({ ...draft, aliases: v })} />
            </Field>

            <Field
              label={t('admin_profile_plugins', '插件集')}
              hint={t('admin_mode_plugins_hint', '插件集决定该模式下哪些插件提供的工具、命令和钩子可用；排除项优先级最高。')}
            >
              <div className="flex flex-col gap-2 rounded-lg border border-border p-3">
                <Toggle
                  checked={draft.allPlugins}
                  onChange={(v) => setDraft({ ...draft, allPlugins: v })}
                  label={t('admin_profile_plugins_all', '启用全部插件')}
                />
                {!draft.allPlugins && (
                  <div className="grid max-h-56 grid-cols-2 gap-1.5 overflow-y-auto">
                    {options.plugins.map((name) => (
                      <label key={name} className="flex items-center gap-2 text-xs">
                        <input
                          type="checkbox"
                          checked={draft.plugins.includes(name)}
                          onChange={() => setDraft({ ...draft, plugins: toggleItem(draft.plugins, name) })}
                        />
                        <span className="truncate font-mono">{name}</span>
                      </label>
                    ))}
                  </div>
                )}
                <div className="mt-1 flex flex-col gap-1.5">
                  <span className="text-[11px] font-medium text-muted">
                    {t('admin_mode_excluded_plugins', '排除的插件（优先级高于「全部插件」）')}
                  </span>
                  <div className="grid max-h-40 grid-cols-2 gap-1.5 overflow-y-auto">
                    {options.plugins.map((name) => (
                      <label key={`ex-${name}`} className="flex items-center gap-2 text-xs">
                        <input
                          type="checkbox"
                          checked={draft.excludedPlugins.includes(name)}
                          onChange={() => setDraft({ ...draft, excludedPlugins: toggleItem(draft.excludedPlugins, name) })}
                        />
                        <span className="truncate font-mono">{name}</span>
                      </label>
                    ))}
                  </div>
                </div>
              </div>
            </Field>

            <Field
              label={t('admin_profile_tools', '函数工具')}
              hint={t('admin_mode_tools_hint', '工具白名单只影响暴露给模型的 function-calling 定义；执行阶段同样会校验。')}
            >
              <div className="flex flex-col gap-2 rounded-lg border border-border p-3">
                <div className="flex flex-wrap gap-3 text-sm">
                  {(['all', 'none', 'custom'] as ToolMode[]).map((mode) => (
                    <label key={mode} className="flex items-center gap-2">
                      <input
                        type="radio"
                        name="modeToolMode"
                        checked={draft.toolMode === mode}
                        onChange={() => setDraft({ ...draft, toolMode: mode })}
                      />
                      {mode === 'all'
                        ? t('admin_profile_tools_all', '全部工具')
                        : mode === 'none'
                          ? t('admin_profile_tools_none', '禁用全部工具')
                          : t('admin_profile_tools_custom', '自定义白名单')}
                    </label>
                  ))}
                </div>
                {draft.toolMode === 'custom' && (
                  <div className="grid max-h-56 grid-cols-2 gap-1.5 overflow-y-auto">
                    {options.tools.map((name) => (
                      <label key={name} className="flex items-center gap-2 text-xs">
                        <input
                          type="checkbox"
                          checked={draft.tools.includes(name)}
                          onChange={() => setDraft({ ...draft, tools: toggleItem(draft.tools, name) })}
                        />
                        <span className="truncate font-mono">{name}</span>
                      </label>
                    ))}
                  </div>
                )}
              </div>
            </Field>

            <Field
              label={t('admin_mode_prompt', '模式提示词')}
              hint={t('admin_mode_prompt_hint', '追加到系统提示词中，用来约束该模式下的行为。')}
            >
              <TextArea
                value={draft.prompt}
                onChange={(v) => setDraft({ ...draft, prompt: v })}
                rows={6}
                mono
                placeholder={t('admin_mode_prompt_placeholder', '例如：只做分析，不修改文件。')}
              />
            </Field>
          </div>
        )}
      </AdminModal>
    </div>
  );
}
