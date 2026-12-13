import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { Button, Spinner } from '@heroui/react';
import { t } from '../../lib/i18n';
import { confirmDialog } from '../../lib/confirm';
import { AdminModal, Badge, Card, EmptyState, Field, TextArea, TextInput, Toggle } from './ui';
import type { ConfigProfile, ConfigProfileOptions } from '../../types';

type ToolMode = 'all' | 'none' | 'custom';
type Tri = 'inherit' | 'on' | 'off';

interface Draft {
  id?: string;
  name: string;
  personaEnabled: boolean;
  character_id: string;
  system_prompt: string;
  botName: string;
  allPlugins: boolean;
  plugins: string[];
  toolMode: ToolMode;
  tools: string[];
  mainModelEnabled: boolean;
  mainModelRaw: Record<string, unknown>;
  mainApiKey: string;
  mainBaseUrl: string;
  mainModelName: string;
  mainParams: string;
  mainSupportsVision: boolean;
  plannerEnabled: Tri;
  plannerApiKey: string;
  plannerBaseUrl: string;
  plannerModel: string;
  plannerSystemPrompt: string;
  plannerHistorySize: string;
  plannerRespondPrivate: Tri;
  plannerRequireTrigger: Tri;
  plannerThreshold: string;
  plannerWakeWords: string;
}

function plannerOf(p?: ConfigProfile): Record<string, unknown> {
  return p && p.planner && typeof p.planner === 'object' ? (p.planner as Record<string, unknown>) : {};
}

function mainModelOf(p?: ConfigProfile): Record<string, unknown> {
  return p && p.main_model && typeof p.main_model === 'object'
    ? (p.main_model as Record<string, unknown>)
    : {};
}

function paramsText(value: unknown): string {
  return value && typeof value === 'object' && Object.keys(value as Record<string, unknown>).length
    ? JSON.stringify(value, null, 2)
    : '';
}

function triOf(value: unknown): Tri {
  return value === true ? 'on' : value === false ? 'off' : 'inherit';
}

interface RouteRow {
  pattern: string;
  id: string;
}

const EMPTY_OPTIONS: ConfigProfileOptions = { personas: [], plugins: [], tools: [] };

function toRows(routes: Record<string, string>): RouteRow[] {
  return Object.entries(routes).map(([pattern, id]) => ({ pattern, id }));
}

export function ProfilesSection({
  onStatus,
}: {
  onStatus: (msg: string, kind?: string) => void;
}): ReactNode {
  const [profiles, setProfiles] = useState<ConfigProfile[]>([]);
  const [routes, setRoutes] = useState<RouteRow[]>([]);
  const [options, setOptions] = useState<ConfigProfileOptions>(EMPTY_OPTIONS);
  const [loading, setLoading] = useState(true);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [saving, setSaving] = useState(false);
  const [savingRoutes, setSavingRoutes] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [pRes, oRes] = await Promise.all([
        fetch('/api/admin/profiles'),
        fetch('/api/admin/profile-options'),
      ]);
      const pData = await pRes.json();
      const oData = await oRes.json();
      if (pData.success) {
        setProfiles(pData.profiles || []);
        setRoutes(toRows(pData.routes || {}));
        onStatus('');
      } else {
        onStatus(pData.error || 'load failed', 'err');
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

  const openNew = () => {
    setDraft({
      name: '',
      personaEnabled: false,
      character_id: '',
      system_prompt: '',
      botName: '',
      allPlugins: true,
      plugins: [],
      toolMode: 'all',
      tools: [],
      mainModelEnabled: false,
      mainModelRaw: {},
      mainApiKey: '',
      mainBaseUrl: '',
      mainModelName: '',
      mainParams: '',
      mainSupportsVision: false,
      plannerEnabled: 'inherit',
      plannerApiKey: '',
      plannerBaseUrl: '',
      plannerModel: '',
      plannerSystemPrompt: '',
      plannerHistorySize: '',
      plannerRespondPrivate: 'inherit',
      plannerRequireTrigger: 'inherit',
      plannerThreshold: '',
      plannerWakeWords: '',
    });
  };

  const openEdit = (p: ConfigProfile) => {
    const allPlugins = p.plugins.includes('*');
    const toolMode: ToolMode = p.tools === null ? 'all' : p.tools.length === 0 ? 'none' : 'custom';
    const mainModel = mainModelOf(p);
    const planner = plannerOf(p);
    const model = (planner.model && typeof planner.model === 'object' ? planner.model : {}) as Record<string, unknown>;
    const trigger = (planner.trigger && typeof planner.trigger === 'object' ? planner.trigger : {}) as Record<string, unknown>;
    const necessity = (trigger.reply_necessity && typeof trigger.reply_necessity === 'object'
      ? trigger.reply_necessity
      : {}) as Record<string, unknown>;
    setDraft({
      id: p.id,
      name: p.name,
      personaEnabled: !!p.persona,
      character_id: p.persona?.character_id || '',
      system_prompt: p.persona?.system_prompt || '',
      botName: p.bot_name || '',
      allPlugins,
      plugins: allPlugins ? [] : p.plugins.filter((x) => x !== '*'),
      toolMode,
      tools: p.tools || [],
      mainModelEnabled: Object.keys(mainModel).length > 0,
      mainModelRaw: mainModel,
      mainApiKey: String(mainModel.api_key || ''),
      mainBaseUrl: String(mainModel.base_url || ''),
      mainModelName: String(mainModel.model || ''),
      mainParams: paramsText(mainModel.params),
      mainSupportsVision: !!mainModel.supports_vision,
      plannerEnabled: triOf(planner.enabled),
      plannerApiKey: String(model.api_key || ''),
      plannerBaseUrl: String(model.base_url || ''),
      plannerModel: String(model.model || ''),
      plannerSystemPrompt: String(planner.system_prompt || ''),
      plannerHistorySize: planner.history_size != null ? String(planner.history_size) : '',
      plannerRespondPrivate: triOf(trigger.respond_to_private),
      plannerRequireTrigger: triOf(trigger.require_trigger_in_group),
      plannerThreshold: necessity.threshold != null ? String(necessity.threshold) : '',
      plannerWakeWords: Array.isArray(trigger.wake_words) ? trigger.wake_words.join(', ') : '',
    });
  };

  const importPersona = (pid: string) => {
    if (!draft) return;
    const persona = options.personas.find((x) => x.id === pid);
    if (!persona) return;
    setDraft({ ...draft, character_id: persona.character_id, system_prompt: persona.system_prompt });
  };

  const toggleItem = (list: string[], value: string): string[] =>
    list.includes(value) ? list.filter((x) => x !== value) : [...list, value];

  const save = async () => {
    if (!draft) return;
    if (!draft.name.trim()) {
      onStatus(t('admin_profile_name_required', '档案名称不能为空'), 'err');
      return;
    }
    let mainModel: Record<string, unknown> | null = null;
    if (draft.mainModelEnabled) {
      // Keep fields this form does not expose (timeout / max_retries /
      // resume_interrupted_stream) so editing in the WebUI never drops them.
      const fields: Record<string, unknown> = { ...draft.mainModelRaw };
      for (const key of ['api_key', 'base_url', 'model', 'params']) delete fields[key];
      if (draft.mainApiKey.trim()) fields.api_key = draft.mainApiKey.trim();
      if (draft.mainBaseUrl.trim()) fields.base_url = draft.mainBaseUrl.trim();
      if (draft.mainModelName.trim()) fields.model = draft.mainModelName.trim();
      if (draft.mainParams.trim()) {
        try {
          const parsed = JSON.parse(draft.mainParams);
          if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
            throw new Error('params must be an object');
          }
          fields.params = parsed;
        } catch {
          onStatus(t('admin_profile_main_model_params_invalid', '主模型参数不是合法的 JSON 对象'), 'err');
          return;
        }
      }
      const transportKeys = ['api_key', 'base_url', 'model', 'params', 'timeout', 'max_retries'];
      if (!transportKeys.some((key) => key in fields)) {
        onStatus(t('admin_profile_main_model_required', '请至少填写模型名、API 地址或参数'), 'err');
        return;
      }
      fields.supports_vision = draft.mainSupportsVision;
      mainModel = fields;
    }

    setSaving(true);
    try {
      const planner: Record<string, unknown> = {};
      if (draft.plannerEnabled !== 'inherit') planner.enabled = draft.plannerEnabled === 'on';
      if (draft.plannerHistorySize.trim()) {
        const n = Number(draft.plannerHistorySize);
        if (!Number.isNaN(n)) planner.history_size = n;
      }
      if (draft.plannerSystemPrompt.trim()) planner.system_prompt = draft.plannerSystemPrompt;
      const plannerModel: Record<string, unknown> = {};
      if (draft.plannerApiKey.trim()) plannerModel.api_key = draft.plannerApiKey.trim();
      if (draft.plannerBaseUrl.trim()) plannerModel.base_url = draft.plannerBaseUrl.trim();
      if (draft.plannerModel.trim()) plannerModel.model = draft.plannerModel.trim();
      if (Object.keys(plannerModel).length) planner.model = plannerModel;

      const trigger: Record<string, unknown> = {};
      if (draft.plannerRespondPrivate !== 'inherit') {
        trigger.respond_to_private = draft.plannerRespondPrivate === 'on';
      }
      if (draft.plannerRequireTrigger !== 'inherit') {
        trigger.require_trigger_in_group = draft.plannerRequireTrigger === 'on';
      }
      if (draft.plannerThreshold.trim()) {
        const n = Number(draft.plannerThreshold);
        if (!Number.isNaN(n)) trigger.reply_necessity = { threshold: n };
      }
      const words = draft.plannerWakeWords.split(/[,，\s]+/).map((w) => w.trim()).filter(Boolean);
      if (words.length) trigger.wake_words = words;
      if (Object.keys(trigger).length) planner.trigger = trigger;

      const payload = {
        id: draft.id,
        name: draft.name,
        persona: draft.personaEnabled
          ? { character_id: draft.character_id, system_prompt: draft.system_prompt }
          : null,
        bot_name: draft.botName.trim() || null,
        plugins: draft.allPlugins ? ['*'] : draft.plugins,
        tools: draft.toolMode === 'all' ? null : draft.toolMode === 'none' ? [] : draft.tools,
        main_model: mainModel,
        planner: Object.keys(planner).length ? planner : null,
      };
      const res = await fetch('/api/admin/profiles', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (data.success) {
        setProfiles(data.profiles || []);
        setRoutes(toRows(data.routes || {}));
        setDraft(null);
        onStatus(t('admin_profile_saved', '已保存'), 'ok');
      } else {
        onStatus(data.error || 'save failed', 'err');
      }
    } catch (e) {
      onStatus(String(e), 'err');
    } finally {
      setSaving(false);
    }
  };

  const remove = async (p: ConfigProfile) => {
    const ok = await confirmDialog({
      title: t('admin_profile_delete', '删除档案'),
      description: t('admin_profile_delete_confirm', '删除档案「{name}」？引用它的路由会一并移除。').replace('{name}', p.name),
      confirmLabel: t('settings_memory_delete', '删除'),
      danger: true,
    });
    if (!ok) return;
    try {
      const res = await fetch('/api/admin/profiles/' + encodeURIComponent(p.id), { method: 'DELETE' });
      const data = await res.json();
      if (data.success) {
        setProfiles(data.profiles || []);
        setRoutes(toRows(data.routes || {}));
        onStatus(t('settings_memory_deleted', '已删除'), 'ok');
      } else {
        onStatus(data.error || 'delete failed', 'err');
      }
    } catch (e) {
      onStatus(String(e), 'err');
    }
  };

  const saveRoutes = async () => {
    setSavingRoutes(true);
    try {
      const map: Record<string, string> = {};
      for (const row of routes) {
        const pattern = row.pattern.trim();
        const id = row.id.trim();
        if (pattern && id) map[pattern] = id;
      }
      const res = await fetch('/api/admin/profiles/routes', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ routes: map }),
      });
      const data = await res.json();
      if (data.success) {
        setProfiles(data.profiles || []);
        setRoutes(toRows(data.routes || {}));
        onStatus(t('admin_profile_routes_saved', '路由表已保存'), 'ok');
      } else {
        onStatus(data.error || 'save failed', 'err');
      }
    } catch (e) {
      onStatus(String(e), 'err');
    } finally {
      setSavingRoutes(false);
    }
  };

  const profileName = (id: string) => {
    if (id === 'default') return t('admin_profile_default', '默认档案');
    return profiles.find((p) => p.id === id)?.name || id;
  };

  const pluginSummary = (p: ConfigProfile) => {
    if (p.plugins.includes('*')) return t('admin_profile_summary_all_plugins', '全部插件');
    if (p.plugins.length === 0) return t('admin_profile_summary_no_plugins', '无插件');
    return t('admin_profile_summary_plugin_count', '{n} 个插件').replace('{n}', String(p.plugins.length));
  };

  const toolSummary = (p: ConfigProfile) => {
    if (p.tools === null) return t('admin_profile_summary_all_tools', '全部工具');
    if (p.tools.length === 0) return t('admin_profile_summary_no_tools', '无工具');
    return t('admin_profile_summary_tool_count', '{n} 个工具').replace('{n}', String(p.tools.length));
  };

  const selectClass =
    'w-full rounded-lg border border-border bg-field px-3 py-2 text-sm outline-none focus:border-accent';

  return (
    <div className="mx-auto flex max-w-4xl flex-col gap-4 p-3 sm:p-5">
      <div className="flex flex-col items-start gap-2 sm:flex-row sm:items-center sm:justify-between">
        <p className="min-w-0 text-xs text-muted">{t('admin_profile_hint')}</p>
        <Button size="sm" onPress={openNew}>
          {t('admin_profile_new', '新建档案')}
        </Button>
      </div>

      {loading && profiles.length === 0 ? (
        <div className="flex h-40 items-center justify-center">
          <Spinner />
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          {profiles.map((p) => {
            const isDefault = !!p.is_default;
            return (
              <div
                key={p.id}
                className={`flex flex-col gap-2 rounded-2xl border bg-surface p-4 ${
                  isDefault ? 'border-border opacity-90' : 'border-border'
                }`}
              >
                <div className="flex items-center gap-2">
                  <span className="truncate font-semibold">{p.name}</span>
                  {isDefault && <Badge tone="muted">{t('admin_profile_default', '默认档案')}</Badge>}
                </div>
                <div className="truncate font-mono text-[11px] text-muted">
                  {p.persona ? p.persona.character_id || '—' : t('admin_profile_summary_global_persona', '全局人格')}
                </div>
                <div className="flex flex-wrap gap-1.5">
                  <Badge tone="default">{pluginSummary(p)}</Badge>
                  <Badge tone="default">{toolSummary(p)}</Badge>
                  {p.bot_name && (
                    <Badge tone="default">
                      {t('admin_profile_summary_bot_name', '机器人名')}: {p.bot_name}
                    </Badge>
                  )}
                  {p.main_model && <Badge tone="accent">{t('admin_profile_summary_main_model', '主模型自定义')}</Badge>}
                  {p.planner && <Badge tone="accent">{t('admin_profile_summary_planner', 'Planner 自定义')}</Badge>}
                </div>
                {isDefault ? (
                  <p className="text-[11px] text-muted">{t('admin_profile_default_note', '默认档案即全局 config.json，不可编辑或删除。')}</p>
                ) : (
                  <div className="mt-auto flex justify-end gap-1 pt-1">
                    <Button size="sm" variant="secondary" onPress={() => openEdit(p)}>
                      {t('admin_edit', '编辑')}
                    </Button>
                    <Button size="sm" variant="danger-soft" onPress={() => remove(p)}>
                      {t('settings_memory_delete', '删除')}
                    </Button>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      <Card
        title={t('admin_profile_routes_title', '路由表')}
        description={t('admin_profile_routes_hint')}
        actions={
          <>
            <Button
              size="sm"
              variant="secondary"
              onPress={() => setRoutes([...routes, { pattern: 'qq:group:', id: profiles[0]?.id || 'default' }])}
            >
              {t('admin_profile_routes_add', '添加规则')}
            </Button>
            <Button size="sm" onPress={saveRoutes} isDisabled={savingRoutes}>
              {t('admin_profile_routes_save', '保存路由表')}
            </Button>
          </>
        }
      >
        {routes.length === 0 ? (
          <EmptyState text={t('admin_profile_routes_empty', '暂无路由规则')} />
        ) : (
          <div className="flex flex-col gap-2">
            {routes.map((row, idx) => (
              <div key={idx} className="flex items-center gap-2">
                <input
                  value={row.pattern}
                  spellCheck={false}
                  placeholder="qq:group:123456"
                  onChange={(e) => {
                    const next = [...routes];
                    next[idx] = { ...row, pattern: e.target.value };
                    setRoutes(next);
                  }}
                  className="min-w-0 flex-1 rounded-lg border border-border bg-field px-3 py-2 font-mono text-[13px] outline-none focus:border-accent"
                />
                <select
                  value={row.id}
                  onChange={(e) => {
                    const next = [...routes];
                    next[idx] = { ...row, id: e.target.value };
                    setRoutes(next);
                  }}
                  className="w-full shrink-0 rounded-lg border border-border bg-field px-3 py-2 text-sm outline-none focus:border-accent sm:w-44"
                >
                  <option value="default">{t('admin_profile_default', '默认档案')}</option>
                  {profiles
                    .filter((p) => !p.is_default)
                    .map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name}
                      </option>
                    ))}
                </select>
                <Button
                  size="sm"
                  variant="danger-soft"
                  onPress={() => setRoutes(routes.filter((_, i) => i !== idx))}
                >
                  {t('admin_profile_routes_delete', '删除')}
                </Button>
              </div>
            ))}
          </div>
        )}
      </Card>

      <AdminModal
        open={!!draft}
        title={draft?.id ? t('admin_profile_edit', '编辑档案') : t('admin_profile_new', '新建档案')}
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
            <Field label={t('admin_profile_name', '档案名称')}>
              <TextInput
                value={draft.name}
                onChange={(v) => setDraft({ ...draft, name: v })}
                placeholder={t('admin_profile_group_placeholder', '群 123456 配置')}
              />
            </Field>

            {draft.id && (
              <Field label={t('admin_profile_id', '档案 ID')} hint={t('admin_profile_id_hint')}>
                <TextInput value={draft.id} onChange={() => {}} mono />
              </Field>
            )}

            <Field label={t('admin_profile_persona', '人格')}>
              <div className="flex flex-col gap-2 rounded-lg border border-border p-3">
                <label className="flex items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={draft.personaEnabled}
                    onChange={(e) => setDraft({ ...draft, personaEnabled: e.target.checked })}
                  />
                  {t('admin_profile_persona_inherit', '使用全局人格')}
                </label>
                <span className="text-[11px] text-muted">
                  {t('admin_profile_persona_inherit_hint')}
                </span>
                {draft.personaEnabled && (
                  <>
                    <select
                      className={selectClass}
                      value=""
                      onChange={(e) => importPersona(e.target.value)}
                    >
                      <option value="">{t('admin_profile_persona_pick', '从现有人格导入')}</option>
                      {options.personas.map((p) => (
                        <option key={p.id} value={p.id}>
                          {p.name}
                        </option>
                      ))}
                    </select>
                    <TextInput
                      value={draft.character_id}
                      onChange={(v) => setDraft({ ...draft, character_id: v })}
                      placeholder={t('admin_profile_persona_character_id', '角色 ID')}
                    />
                    <TextArea
                      value={draft.system_prompt}
                      onChange={(v) => setDraft({ ...draft, system_prompt: v })}
                      rows={8}
                      mono
                      placeholder={t('admin_profile_persona_prompt', '系统提示词')}
                    />
                  </>
                )}
              </div>
            </Field>

            <Field
              label={t('admin_profile_bot_name', '机器人名称（QQ）')}
              hint={t(
                'admin_profile_bot_name_hint',
                '只影响本档案会话里 QQ 上下文与 @ 渲染中机器人自己的显示名；留空沿用 qq_adapter 的 bot.nickname。唤醒词仍按 qq_adapter 配置，不受影响。',
              )}
            >
              <TextInput
                value={draft.botName}
                onChange={(v) => setDraft({ ...draft, botName: v })}
                placeholder={t('admin_profile_bot_name_placeholder', '留空继承全局 bot.nickname')}
              />
            </Field>

            <Field label={t('admin_profile_plugins', '插件集')} hint={t('admin_profile_plugins_hint')}>
              <div className="flex flex-col gap-2 rounded-lg border border-border p-3">
                <label className="flex items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={draft.allPlugins}
                    onChange={(e) => setDraft({ ...draft, allPlugins: e.target.checked })}
                  />
                  {t('admin_profile_plugins_all', '启用全部插件')}
                </label>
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
              </div>
            </Field>

            <Field label={t('admin_profile_tools', '函数工具')} hint={t('admin_profile_tools_hint')}>
              <div className="flex flex-col gap-2 rounded-lg border border-border p-3">
                <div className="flex flex-wrap gap-3 text-sm">
                  {(['all', 'none', 'custom'] as ToolMode[]).map((mode) => (
                    <label key={mode} className="flex items-center gap-2">
                      <input
                        type="radio"
                        name="toolMode"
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

            <Field label={t('admin_profile_main_model', '主回复模型（Main Model）')} hint={t('admin_profile_main_model_hint')}>
              <div className="flex flex-col gap-3 rounded-lg border border-border p-3">
                <Toggle
                  checked={draft.mainModelEnabled}
                  onChange={(v) => setDraft({ ...draft, mainModelEnabled: v })}
                  label={t('admin_profile_main_model_enable', '为这个档案单独指定主回复模型')}
                />
                {draft.mainModelEnabled && (
                  <>
                    <div className="grid grid-cols-1 gap-2 md:grid-cols-3">
                      <Field label={t('admin_profile_main_model_api_key', 'API Key')}>
                        <TextInput
                          value={draft.mainApiKey}
                          onChange={(v) => setDraft({ ...draft, mainApiKey: v })}
                          placeholder={t('admin_profile_main_model_inherit_placeholder', '留空继承全局')}
                        />
                      </Field>
                      <Field label={t('admin_profile_main_model_base_url', 'Base URL')}>
                        <TextInput
                          value={draft.mainBaseUrl}
                          onChange={(v) => setDraft({ ...draft, mainBaseUrl: v })}
                          placeholder={t('admin_profile_main_model_inherit_placeholder', '留空继承全局')}
                        />
                      </Field>
                      <Field label={t('admin_profile_main_model_name', '模型名')}>
                        <TextInput
                          value={draft.mainModelName}
                          onChange={(v) => setDraft({ ...draft, mainModelName: v })}
                          placeholder={t('admin_profile_main_model_inherit_placeholder', '留空继承全局')}
                        />
                      </Field>
                    </div>
                    <Field
                      label={t('admin_profile_main_model_params', '参数 (JSON)')}
                      hint={t('admin_profile_main_model_params_hint', '例如 temperature / max_tokens；留空继承全局。')}
                    >
                      <TextArea
                        value={draft.mainParams}
                        onChange={(v) => setDraft({ ...draft, mainParams: v })}
                        rows={4}
                        mono
                        placeholder={'{\n  "temperature": 1\n}'}
                      />
                    </Field>
                    <Toggle
                      checked={draft.mainSupportsVision}
                      onChange={(v) => setDraft({ ...draft, mainSupportsVision: v })}
                      label={t('admin_profile_main_model_supports_vision', '该模型支持视觉（图片输入）')}
                    />
                    <span className="text-[11px] text-muted">
                      {t('admin_profile_main_model_note', '人格仍由上面的「人格」区块决定；这里只替换实际回复所使用的模型与连接参数。')}
                    </span>
                  </>
                )}
              </div>
            </Field>

            <Field label={t('admin_profile_planner', '回复决策（Planner）')} hint={t('admin_profile_planner_hint')}>
              <div className="flex flex-col gap-3 rounded-lg border border-border p-3">
                <Field label={t('admin_profile_planner_mode', '启用决策模型')}>
                  <select
                    className={selectClass}
                    value={draft.plannerEnabled}
                    onChange={(e) => setDraft({ ...draft, plannerEnabled: e.target.value as Tri })}
                  >
                    <option value="inherit">{t('admin_profile_inherit', '继承全局')}</option>
                    <option value="on">{t('admin_profile_on', '启用')}</option>
                    <option value="off">{t('admin_profile_off', '禁用')}</option>
                  </select>
                </Field>
                <div className="grid grid-cols-1 gap-2 md:grid-cols-3">
                  <Field label={t('admin_profile_planner_api_key', 'API Key')}>
                    <TextInput value={draft.plannerApiKey} onChange={(v) => setDraft({ ...draft, plannerApiKey: v })} />
                  </Field>
                  <Field label={t('admin_profile_planner_base_url', 'Base URL')}>
                    <TextInput value={draft.plannerBaseUrl} onChange={(v) => setDraft({ ...draft, plannerBaseUrl: v })} />
                  </Field>
                  <Field label={t('admin_profile_planner_model_name', '模型名')}>
                    <TextInput value={draft.plannerModel} onChange={(v) => setDraft({ ...draft, plannerModel: v })} />
                  </Field>
                </div>
                <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                  <Field label={t('admin_profile_planner_history_size', '决策历史条数')}>
                    <TextInput
                      type="number"
                      value={draft.plannerHistorySize}
                      onChange={(v) => setDraft({ ...draft, plannerHistorySize: v })}
                    />
                  </Field>
                  <Field label={t('admin_profile_planner_system_prompt', '决策系统提示词')}>
                    <TextInput
                      value={draft.plannerSystemPrompt}
                      onChange={(v) => setDraft({ ...draft, plannerSystemPrompt: v })}
                    />
                  </Field>
                </div>
                <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                  <Field label={t('admin_profile_planner_respond_private', '私聊自动回复')}>
                    <select
                      className={selectClass}
                      value={draft.plannerRespondPrivate}
                      onChange={(e) => setDraft({ ...draft, plannerRespondPrivate: e.target.value as Tri })}
                    >
                      <option value="inherit">{t('admin_profile_inherit', '继承全局')}</option>
                      <option value="on">{t('admin_profile_on', '启用')}</option>
                      <option value="off">{t('admin_profile_off', '禁用')}</option>
                    </select>
                  </Field>
                  <Field label={t('admin_profile_planner_require_trigger', '群聊必须唤醒')}>
                    <select
                      className={selectClass}
                      value={draft.plannerRequireTrigger}
                      onChange={(e) => setDraft({ ...draft, plannerRequireTrigger: e.target.value as Tri })}
                    >
                      <option value="inherit">{t('admin_profile_inherit', '继承全局')}</option>
                      <option value="on">{t('admin_profile_on', '启用')}</option>
                      <option value="off">{t('admin_profile_off', '禁用')}</option>
                    </select>
                  </Field>
                </div>
                <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                  <Field label={t('admin_profile_planner_threshold', '回复必要性阈值')}>
                    <TextInput
                      type="number"
                      value={draft.plannerThreshold}
                      onChange={(v) => setDraft({ ...draft, plannerThreshold: v })}
                    />
                  </Field>
                  <Field label={t('admin_profile_planner_wake_words', '唤醒词（逗号分隔）')}>
                    <TextInput
                      value={draft.plannerWakeWords}
                      onChange={(v) => setDraft({ ...draft, plannerWakeWords: v })}
                    />
                  </Field>
                </div>
              </div>
            </Field>
          </div>
        )}
      </AdminModal>
    </div>
  );
}
