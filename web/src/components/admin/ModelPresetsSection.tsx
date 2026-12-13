import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { Button, Spinner } from '@heroui/react';
import { t } from '../../lib/i18n';
import { confirmDialog } from '../../lib/confirm';
import { AdminModal, Badge, Card, EmptyState, Field, TextArea, TextInput, Toggle } from './ui';
import type { AdminModelPreset, AdminModelPresets } from '../../types';

interface Draft {
  id?: string;
  name: string;
  provider: string;
  model: string;
  base_url: string;
  api_key: string;
  supports_vision: boolean;
  resume_interrupted_stream: boolean;
  params: string;
  timeout: string;
  max_retries: string;
}

function paramsText(value: Record<string, unknown> | undefined): string {
  return value && Object.keys(value).length ? JSON.stringify(value, null, 2) : '';
}

function toDraft(preset: AdminModelPreset): Draft {
  return {
    id: preset.id,
    name: preset.name || '',
    provider: preset.provider || '',
    model: preset.model || '',
    base_url: preset.base_url || '',
    api_key: preset.api_key || '',
    supports_vision: !!preset.supports_vision,
    resume_interrupted_stream: preset.resume_interrupted_stream !== false,
    params: paramsText(preset.params),
    timeout: preset.timeout == null ? '' : JSON.stringify(preset.timeout),
    max_retries: preset.max_retries == null ? '' : String(preset.max_retries),
  };
}

function hostOf(baseUrl: string): string {
  try {
    return new URL(baseUrl).host;
  } catch {
    return baseUrl;
  }
}

export function ModelPresetsSection({
  onStatus,
}: {
  onStatus: (msg: string, kind?: string) => void;
}): ReactNode {
  const [models, setModels] = useState<AdminModelPreset[]>([]);
  const [activeId, setActiveId] = useState('');
  const [loading, setLoading] = useState(true);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [saving, setSaving] = useState(false);
  const [switching, setSwitching] = useState('');
  const [reveal, setReveal] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetch('/api/admin/model-presets');
      const data = (await res.json()) as AdminModelPresets & { success: boolean; error?: string };
      if (data.success) {
        setModels(data.models || []);
        setActiveId(data.active_model_id || '');
        onStatus('');
      } else {
        onStatus(data.error || 'load failed', 'err');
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
    setReveal(false);
    setDraft({
      name: '',
      provider: '',
      model: '',
      base_url: '',
      api_key: '',
      supports_vision: false,
      resume_interrupted_stream: true,
      params: '',
      timeout: '',
      max_retries: '',
    });
  };

  const openEdit = (preset: AdminModelPreset) => {
    setReveal(false);
    setDraft(toDraft(preset));
  };

  const save = async () => {
    if (!draft) return;
    if (!draft.model.trim()) {
      onStatus(t('admin_model_name_required', '模型名不能为空'), 'err');
      return;
    }
    if (!draft.base_url.trim()) {
      onStatus(t('admin_model_base_url_required', 'API Base URL 不能为空'), 'err');
      return;
    }

    let params: Record<string, unknown> = {};
    if (draft.params.trim()) {
      try {
        const parsed = JSON.parse(draft.params);
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('object');
        params = parsed as Record<string, unknown>;
      } catch {
        onStatus(t('admin_model_params_invalid', 'params 不是合法的 JSON'), 'err');
        return;
      }
    }

    const payload: Record<string, unknown> = {
      id: draft.id || undefined,
      name: draft.name.trim() || draft.model.trim(),
      provider: draft.provider.trim(),
      model: draft.model.trim(),
      base_url: draft.base_url.trim(),
      api_key: draft.api_key,
      params,
      supports_vision: draft.supports_vision,
      resume_interrupted_stream: draft.resume_interrupted_stream,
    };
    if (draft.timeout.trim()) {
      try {
        payload.timeout = JSON.parse(draft.timeout);
      } catch {
        const n = Number(draft.timeout);
        if (!isNaN(n)) payload.timeout = n;
        else {
          onStatus(t('admin_model_timeout_invalid', 'timeout 格式不正确'), 'err');
          return;
        }
      }
    } else {
      payload.timeout = null;
    }
    if (draft.max_retries.trim()) {
      const n = Number(draft.max_retries);
      if (isNaN(n)) {
        onStatus(t('admin_model_retries_invalid', 'max_retries 需要是数字'), 'err');
        return;
      }
      payload.max_retries = n;
    } else {
      payload.max_retries = null;
    }

    setSaving(true);
    onStatus(t('settings_saving', '保存中…'));
    try {
      const res = await fetch('/api/admin/model-presets', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = (await res.json()) as AdminModelPresets & { success: boolean; error?: string };
      if (data.success) {
        setModels(data.models || []);
        setActiveId(data.active_model_id || '');
        setDraft(null);
        onStatus(t('admin_model_preset_saved', '模型已保存'), 'ok');
      } else {
        onStatus(data.error || 'save failed', 'err');
      }
    } catch (e) {
      onStatus(String(e), 'err');
    } finally {
      setSaving(false);
    }
  };

  const activate = async (preset: AdminModelPreset) => {
    setSwitching(preset.id);
    onStatus(t('admin_model_preset_switching', '正在切换…'));
    try {
      const res = await fetch('/api/admin/model-presets/active', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: preset.id }),
      });
      const data = (await res.json()) as AdminModelPresets & {
        success: boolean;
        error?: string;
        note?: string;
      };
      if (data.success) {
        setModels(data.models || []);
        setActiveId(data.active_model_id || preset.id);
        onStatus(data.note || t('admin_model_preset_switched', '已切换模型'), 'ok');
      } else {
        onStatus(data.error || 'switch failed', 'err');
      }
    } catch (e) {
      onStatus(String(e), 'err');
    } finally {
      setSwitching('');
    }
  };

  const remove = async (preset: AdminModelPreset) => {
    const ok = await confirmDialog({
      title: t('admin_model_preset_delete', '删除模型'),
      description: t('admin_model_preset_delete_confirm', '删除模型「{name}」？').replace('{name}', preset.name),
      confirmLabel: t('settings_memory_delete', '删除'),
      danger: true,
    });
    if (!ok) return;
    try {
      const res = await fetch('/api/admin/model-presets/' + encodeURIComponent(preset.id), {
        method: 'DELETE',
      });
      const data = (await res.json()) as AdminModelPresets & { success: boolean; error?: string };
      if (data.success) {
        setModels(data.models || []);
        setActiveId(data.active_model_id || '');
        onStatus(t('admin_model_preset_deleted', '模型已删除'), 'ok');
      } else {
        onStatus(data.error || 'delete failed', 'err');
      }
    } catch (e) {
      onStatus(String(e), 'err');
    }
  };

  const active = models.find((m) => m.id === activeId);

  return (
    <div className="mx-auto flex max-w-4xl flex-col gap-4 p-3 sm:p-5">
      <div className="flex flex-col items-start gap-2 sm:flex-row sm:items-center sm:justify-between sm:gap-3">
        <p className="min-w-0 text-xs text-muted">
          {t(
            'admin_model_preset_hint',
            '这里维护可快速切换的模型 / 供应商预设。聊天默认跟随当前配置档案的独立模型；档案未设置时使用全局主模型。',
          )}
        </p>
        <Button size="sm" onPress={openNew}>
          {t('admin_model_preset_new', '添加模型')}
        </Button>
      </div>

      <Card
        title={t('admin_model_preset_active_title', '当前主模型')}
        description={t('admin_model_preset_active_hint', '作为全局默认模型；会话选择“跟随配置”时，优先使用所属配置档案的独立模型。')}
        actions={
          active && (
            <Badge tone="success">
              {active.id === 'follow_config'
                ? [active.provider, active.model].filter(Boolean).join(' · ') || active.name
                : active.provider ? `${active.provider} · ${active.model}` : active.model}
            </Badge>
          )
        }
      >
        {active ? (
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className="font-semibold">{active.name}</span>
            <span className="font-mono text-[11px] text-muted">{active.id}</span>
            <span className="text-xs text-muted">{hostOf(active.base_url)}</span>
            {active.supports_vision && <Badge tone="accent">{t('admin_model_vision_badge', '视觉')}</Badge>}
          </div>
        ) : (
          <p className="text-sm text-muted">{t('admin_model_preset_none', '尚未选择模型。')}</p>
        )}
      </Card>

      {loading && models.length === 0 ? (
        <div className="flex h-40 items-center justify-center">
          <Spinner />
        </div>
      ) : models.length === 0 ? (
        <EmptyState text={t('admin_model_preset_empty', '暂无模型预设')} />
      ) : (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          {models.map((preset) => {
            const isActive = preset.id === activeId;
            return (
              <div
                key={preset.id}
                className={`flex flex-col gap-2 rounded-2xl border bg-surface p-4 ${
                  isActive ? 'border-accent/60 shadow-sm shadow-accent/10' : 'border-border'
                }`}
              >
                <div className="flex items-center gap-2">
                  <span className="truncate font-semibold">{preset.name}</span>
                  <span className="shrink-0 font-mono text-[11px] text-muted">{preset.id}</span>
                  {isActive && <Badge tone="success">{t('admin_model_preset_in_use', '使用中')}</Badge>}
                </div>
                <div className="flex flex-wrap gap-1.5 text-[11px] text-muted">
                  {preset.provider && <Badge tone="accent">{preset.provider}</Badge>}
                  <Badge tone="default">{preset.model || '—'}</Badge>
                  {preset.supports_vision && <Badge tone="default">{t('admin_model_vision_badge', '视觉')}</Badge>}
                  {preset.id === 'follow_config' && (
                    <p className="text-[11px] text-muted">
                      {t('admin_model_preset_follow_hint', '跟随当前配置档案的独立模型；档案未设置独立模型时，使用 config.json 的全局主模型。')}
                    </p>
                  )}
                  {preset.source === 'profile' && (
                    <p className="text-[11px] text-muted">
                      {t('admin_model_preset_profile_hint', '来自独立配置档案，请在档案中编辑。')}
                    </p>
                  )}
                  <Badge tone="muted">
                    {preset.source === 'follow_config'
                      ? t('admin_model_preset_source_follow', '跟随配置')
                      : preset.source === 'profile'
                        ? t('admin_model_preset_source_profile', '来自配置档案')
                        : preset.source === 'config'
                          ? t('admin_model_preset_source_config', '来自 config.json')
                          : t('admin_model_preset_source_user', '自定义')}
                  </Badge>
                </div>
                <p className="truncate font-mono text-[11px] text-muted" title={preset.base_url}>
                  {hostOf(preset.base_url)}
                </p>
                <div className="mt-auto flex justify-end gap-1 pt-1">
                  {!isActive && (
                    <Button
                      size="sm"
                      onPress={() => activate(preset)}
                      isDisabled={!!switching}
                    >
                      {switching === preset.id
                        ? t('admin_model_preset_switching', '正在切换…')
                        : t('admin_model_preset_switch', '切换')}
                    </Button>
                  )}
                  {!preset.read_only && (
                    <>
                      <Button size="sm" variant="secondary" onPress={() => openEdit(preset)}>
                        {t('admin_edit', '编辑')}
                      </Button>
                      <Button size="sm" variant="danger-soft" onPress={() => remove(preset)}>
                        {t('settings_memory_delete', '删除')}
                      </Button>
                    </>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}

      <AdminModal
        open={!!draft}
        title={draft?.id ? t('admin_model_preset_edit', '编辑模型') : t('admin_model_preset_new', '添加模型')}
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
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <Field label={t('admin_model_preset_name', '显示名称')}>
                <TextInput
                  value={draft.name}
                  onChange={(v) => setDraft({ ...draft, name: v })}
                  placeholder="DeepSeek Flash"
                />
              </Field>
              <Field
                label={t('admin_model_preset_id', '模型 ID')}
                hint={t('admin_model_preset_id_hint', '用于 /model 引用；留空时根据名称自动生成。')}
              >
                <TextInput
                  value={draft.id || ''}
                  onChange={(v) => setDraft({ ...draft, id: v })}
                  placeholder="deepseek-flash"
                  mono
                />
              </Field>
            </div>

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <Field
                label={t('admin_model_preset_provider', '供应商')}
                hint={t('admin_model_preset_provider_hint', '可留空，根据 Base URL 自动识别。')}
              >
                <TextInput
                  value={draft.provider}
                  onChange={(v) => setDraft({ ...draft, provider: v })}
                  placeholder="DeepSeek"
                />
              </Field>
              <Field label={t('admin_model_name', '模型名')}>
                <TextInput
                  value={draft.model}
                  onChange={(v) => setDraft({ ...draft, model: v })}
                  placeholder="deepseek-flash"
                  mono
                />
              </Field>
            </div>

            <Field label={t('admin_model_base_url', 'API Base URL')}>
              <TextInput
                value={draft.base_url}
                onChange={(v) => setDraft({ ...draft, base_url: v })}
                placeholder="https://api.deepseek.com/v1"
                mono
              />
            </Field>

            <Field
              label={t('admin_model_api_key', 'API Key')}
              hint={t('admin_model_api_key_hint', '留空表示保持原密钥不变。')}
            >
              <div className="flex gap-2">
                <input
                  type={reveal ? 'text' : 'password'}
                  value={draft.api_key}
                  spellCheck={false}
                  autoComplete="off"
                  onChange={(e) => setDraft({ ...draft, api_key: e.target.value })}
                  className="w-full rounded-lg border border-border bg-field px-3 py-2 font-mono text-[13px] outline-none focus:border-accent"
                />
                <Button size="sm" variant="secondary" onPress={() => setReveal((v) => !v)}>
                  {reveal ? t('admin_hide', '隐藏') : t('admin_show', '显示')}
                </Button>
              </div>
            </Field>

            <Field
              label={t('admin_model_params', '参数 (JSON)')}
              hint={t('admin_model_params_hint', '例如 temperature / max_tokens / reasoning_effort。')}
            >
              <TextArea
                value={draft.params}
                onChange={(v) => setDraft({ ...draft, params: v })}
                rows={5}
                mono
                placeholder={'{\n  "temperature": 1\n}'}
              />
            </Field>

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <Field label="timeout">
                <TextInput
                  value={draft.timeout}
                  onChange={(v) => setDraft({ ...draft, timeout: v })}
                  placeholder="[10, 600]"
                  mono
                />
              </Field>
              <Field label="max_retries">
                <TextInput
                  value={draft.max_retries}
                  onChange={(v) => setDraft({ ...draft, max_retries: v })}
                  placeholder="3"
                  mono
                />
              </Field>
            </div>

            <Toggle
              checked={draft.supports_vision}
              onChange={(v) => setDraft({ ...draft, supports_vision: v })}
              label={t('admin_model_supports_vision', '支持视觉（图片输入）')}
            />
            <Toggle
              checked={draft.resume_interrupted_stream}
              onChange={(v) => setDraft({ ...draft, resume_interrupted_stream: v })}
              label={t('admin_model_preset_resume', '流中断后自动续写')}
            />
          </div>
        )}
      </AdminModal>
    </div>
  );
}
