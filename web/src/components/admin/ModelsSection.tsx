import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { Button, Spinner } from '@heroui/react';
import { t } from '../../lib/i18n';
import { Badge, Card, Field, TextArea, TextInput, Toggle } from './ui';
import type { AdminModelInfo, AdminModels } from '../../types';

type Role = 'main' | 'summary' | 'vision';

interface Draft {
  model: string;
  base_url: string;
  api_key: string;
  supports_vision: boolean;
  params: string;
  timeout: string;
  max_retries: string;
}

function toDraft(info: AdminModelInfo): Draft {
  return {
    model: info.model || '',
    base_url: info.base_url || '',
    api_key: info.api_key || '',
    supports_vision: !!info.supports_vision,
    params: info.params && Object.keys(info.params).length ? JSON.stringify(info.params, null, 2) : '',
    timeout: info.timeout == null ? '' : JSON.stringify(info.timeout),
    max_retries: info.max_retries == null ? '' : String(info.max_retries),
  };
}

export function ModelsSection({
  onStatus,
}: {
  onStatus: (msg: string, kind?: string) => void;
}): ReactNode {
  const [models, setModels] = useState<AdminModels | null>(null);
  const [role, setRole] = useState<Role>('main');
  const [draft, setDraft] = useState<Draft | null>(null);
  const [reveal, setReveal] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetch('/api/admin/models');
      const data = await res.json();
      if (data.success) {
        setModels(data.models);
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

  useEffect(() => {
    if (models) setDraft(toDraft(models[role]));
    setReveal(false);
  }, [models, role]);

  const set = <K extends keyof Draft>(key: K, value: Draft[K]) =>
    setDraft((d) => (d ? { ...d, [key]: value } : d));

  const save = async () => {
    if (!draft) return;
    let params: Record<string, unknown> | undefined;
    if (draft.params.trim()) {
      try {
        params = JSON.parse(draft.params);
      } catch {
        onStatus(t('admin_model_params_invalid', 'params 不是合法的 JSON'), 'err');
        return;
      }
    } else {
      params = {};
    }

    const fields: Record<string, unknown> = {
      model: draft.model.trim(),
      base_url: draft.base_url.trim(),
      api_key: draft.api_key,
      params,
      supports_vision: draft.supports_vision,
    };
    if (draft.timeout.trim()) {
      try {
        fields.timeout = JSON.parse(draft.timeout);
      } catch {
        const n = Number(draft.timeout);
        if (!isNaN(n)) fields.timeout = n;
        else {
          onStatus(t('admin_model_timeout_invalid', 'timeout 格式不正确'), 'err');
          return;
        }
      }
    }
    if (draft.max_retries.trim()) {
      const n = Number(draft.max_retries);
      if (isNaN(n)) {
        onStatus(t('admin_model_retries_invalid', 'max_retries 需要是数字'), 'err');
        return;
      }
      fields.max_retries = n;
    }

    setSaving(true);
    onStatus(t('settings_saving', '保存中…'));
    try {
      const res = await fetch('/api/admin/models', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ role, fields }),
      });
      const data = await res.json();
      if (data.success) {
        setModels(data.models);
        onStatus(data.note || t('settings_saved', '已保存'), 'ok');
      } else {
        onStatus(data.error || 'save failed', 'err');
      }
    } catch (e) {
      onStatus(String(e), 'err');
    } finally {
      setSaving(false);
    }
  };

  if (loading && !models) {
    return (
      <div className="flex h-full items-center justify-center">
        <Spinner />
      </div>
    );
  }
  if (!models || !draft) {
    return <div className="p-8 text-center text-sm text-muted">{t('admin_load_failed', '加载失败')}</div>;
  }

  const roles: { id: Role; label: string }[] = [
    { id: 'main', label: t('admin_model_main', '主模型') },
    { id: 'summary', label: t('admin_model_summary', '摘要模型') },
    { id: 'vision', label: t('admin_model_vision', '视觉模型') },
  ];

  return (
    <div className="mx-auto flex max-w-3xl flex-col gap-4 p-3 sm:p-5">
      <div className="flex gap-1 rounded-lg border border-border p-1">
        {roles.map((r) => (
          <button
            key={r.id}
            type="button"
            className={`flex-1 rounded-md px-3 py-1.5 text-sm transition ${
              role === r.id ? 'bg-accent text-accent-foreground' : 'text-muted hover:bg-surface-hover'
            }`}
            onClick={() => setRole(r.id)}
          >
            {r.label}
          </button>
        ))}
      </div>

      <Card
        title={roles.find((r) => r.id === role)?.label}
        description={t('admin_model_card_hint', '修改后写入 config.json；主模型会热更新，其余重启后生效。')}
        actions={
          <Badge tone={models[role].configured ? 'success' : 'danger'}>
            {models[role].configured ? t('admin_model_configured', '已配置') : t('admin_model_unset', '未配置')}
          </Badge>
        }
      >
        <div className="flex flex-col gap-4">
          <Field label={t('admin_model_name', '模型名')}>
            <TextInput value={draft.model} onChange={(v) => set('model', v)} placeholder="deepseek-flash" mono />
          </Field>
          <Field label={t('admin_model_base_url', 'API Base URL')}>
            <TextInput value={draft.base_url} onChange={(v) => set('base_url', v)} placeholder="https://api.deepseek.com/v1" mono />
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
                onChange={(e) => set('api_key', e.target.value)}
                className="w-full rounded-lg border border-border bg-field px-3 py-2 font-mono text-[13px] outline-none focus:border-accent"
              />
              <Button size="sm" variant="secondary" onPress={() => setReveal((v) => !v)}>
                {reveal ? t('admin_hide', '隐藏') : t('admin_show', '显示')}
              </Button>
            </div>
          </Field>
          <Field label={t('admin_model_params', '参数 (JSON)')} hint={t('admin_model_params_hint', '例如 temperature / max_tokens / reasoning_effort。')}>
            <TextArea value={draft.params} onChange={(v) => set('params', v)} rows={5} mono placeholder={'{\n  "temperature": 1\n}'} />
          </Field>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <Field label="timeout">
              <TextInput value={draft.timeout} onChange={(v) => set('timeout', v)} placeholder="[10, 600]" mono />
            </Field>
            <Field label="max_retries">
              <TextInput value={draft.max_retries} onChange={(v) => set('max_retries', v)} placeholder="3" mono />
            </Field>
          </div>
          <Toggle
            checked={draft.supports_vision}
            onChange={(v) => set('supports_vision', v)}
            label={t('admin_model_supports_vision', '支持视觉（图片输入）')}
          />
        </div>
      </Card>

      <div className="flex justify-end gap-2">
        <Button variant="secondary" onPress={() => models && setDraft(toDraft(models[role]))}>
          {t('settings_reset', '重置')}
        </Button>
        <Button onPress={save} isDisabled={saving}>
          {t('settings_save', '保存')}
        </Button>
      </div>
    </div>
  );
}
