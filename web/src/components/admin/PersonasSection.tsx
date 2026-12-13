import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { Button, Spinner } from '@heroui/react';
import { t } from '../../lib/i18n';
import { confirmDialog } from '../../lib/confirm';
import { AdminModal, Badge, EmptyState, Field, TextArea, TextInput } from './ui';
import type { Persona } from '../../types';

interface Draft {
  id?: string;
  name: string;
  character_id: string;
  description: string;
  system_prompt: string;
}

const EMPTY: Draft = { name: '', character_id: '', description: '', system_prompt: '' };

export function PersonasSection({
  onStatus,
}: {
  onStatus: (msg: string, kind?: string) => void;
}): ReactNode {
  const [personas, setPersonas] = useState<Persona[]>([]);
  const [active, setActive] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetch('/api/admin/personas');
      const data = await res.json();
      if (data.success) {
        setPersonas(data.personas || []);
        setActive(data.active || null);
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

  const activate = async (p: Persona) => {
    onStatus(t('admin_persona_activating', '正在切换…'));
    try {
      const res = await fetch('/api/admin/personas/activate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: p.id }),
      });
      const data = await res.json();
      if (data.success) {
        setPersonas(data.personas || []);
        setActive(data.active || null);
        onStatus(data.warning || data.note || t('admin_persona_activated', '已切换人格'), data.warning ? 'err' : 'ok');
      } else {
        onStatus(data.error || 'activate failed', 'err');
      }
    } catch (e) {
      onStatus(String(e), 'err');
    }
  };

  const save = async () => {
    if (!draft) return;
    if (!draft.name.trim()) {
      onStatus(t('admin_persona_name_required', '名称不能为空'), 'err');
      return;
    }
    setSaving(true);
    try {
      const res = await fetch('/api/admin/personas', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(draft),
      });
      const data = await res.json();
      if (data.success) {
        setPersonas(data.personas || []);
        setActive(data.active || null);
        setDraft(null);
        onStatus(t('settings_saved', '已保存'), 'ok');
      } else {
        onStatus(data.error || 'save failed', 'err');
      }
    } catch (e) {
      onStatus(String(e), 'err');
    } finally {
      setSaving(false);
    }
  };

  const remove = async (p: Persona) => {
    const ok = await confirmDialog({
      title: t('admin_persona_delete', '删除人格'),
      description: t('admin_persona_delete_confirm', '删除人格「{name}」？此操作无法撤销。').replace('{name}', p.name),
      confirmLabel: t('settings_memory_delete', '删除'),
      danger: true,
    });
    if (!ok) return;
    try {
      const res = await fetch('/api/admin/personas/' + encodeURIComponent(p.id), { method: 'DELETE' });
      const data = await res.json();
      if (data.success) {
        setPersonas(data.personas || []);
        setActive(data.active || null);
        onStatus(t('settings_memory_deleted', '已删除'), 'ok');
      } else {
        onStatus(data.error || 'delete failed', 'err');
      }
    } catch (e) {
      onStatus(String(e), 'err');
    }
  };

  return (
    <div className="mx-auto flex max-w-4xl flex-col gap-3 p-3 sm:p-5">
      <div className="flex flex-col items-start gap-2 sm:flex-row sm:items-center sm:justify-between">
        <p className="min-w-0 text-xs text-muted">
          {t('admin_persona_hint', '人格 = 角色名 + 系统提示词。切换后会写入 config.json 并热更新到所有会话。')}
        </p>
        <Button size="sm" onPress={() => setDraft({ ...EMPTY })}>
          {t('admin_persona_new', '新建人格')}
        </Button>
      </div>

      {loading && personas.length === 0 ? (
        <div className="flex h-40 items-center justify-center">
          <Spinner />
        </div>
      ) : personas.length === 0 ? (
        <EmptyState text={t('admin_persona_empty', '暂无自定义人格')} />
      ) : (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          {personas.map((p) => {
            const isActive = p.id === active;
            return (
              <div
                key={p.id}
                className={`flex flex-col gap-2 rounded-2xl border bg-surface p-4 ${
                  isActive ? 'border-accent shadow-sm shadow-accent/10' : 'border-border'
                }`}
              >
                <div className="flex items-start gap-2">
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <span className="truncate font-semibold">{p.name}</span>
                      {isActive && <Badge tone="accent">{t('admin_persona_active', '使用中')}</Badge>}
                    </div>
                    <div className="mt-0.5 truncate font-mono text-[11px] text-muted">
                      {t('admin_persona_character_id', '角色 ID')}: {p.character_id}
                    </div>
                  </div>
                </div>
                {p.description && <div className="text-xs text-muted">{p.description}</div>}
                <p className="line-clamp-3 whitespace-pre-wrap rounded-lg bg-default/60 p-2 font-mono text-[11px] leading-relaxed text-muted">
                  {p.system_prompt.slice(0, 220) || t('admin_persona_no_prompt', '（未设置系统提示词）')}
                </p>
                <div className="mt-auto flex justify-end gap-1 pt-1">
                  <Button size="sm" onPress={() => activate(p)} isDisabled={isActive}>
                    {isActive ? t('admin_persona_in_use', '使用中') : t('admin_persona_activate', '激活')}
                  </Button>
                  <Button
                    size="sm"
                    variant="secondary"
                    onPress={() =>
                      setDraft({
                        id: p.id,
                        name: p.name,
                        character_id: p.character_id,
                        description: p.description,
                        system_prompt: p.system_prompt,
                      })
                    }
                  >
                    {t('admin_edit', '编辑')}
                  </Button>
                  <Button size="sm" variant="danger-soft" onPress={() => remove(p)}>
                    {t('settings_memory_delete', '删除')}
                  </Button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      <AdminModal
        open={!!draft}
        title={draft?.id ? t('admin_persona_edit', '编辑人格') : t('admin_persona_new', '新建人格')}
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
            <Field label={t('admin_persona_name', '人格名称')}>
              <TextInput value={draft.name} onChange={(v) => setDraft({ ...draft, name: v })} placeholder={t('persona_name_placeholder', '猫宫千雪')} />
            </Field>
            <Field label={t('admin_persona_character_id', '角色 ID')} hint={t('admin_persona_character_id_hint', '模型侧的角色标识，可与人格名称一致。')}>
              <TextInput value={draft.character_id} onChange={(v) => setDraft({ ...draft, character_id: v })} />
            </Field>
            <Field label={t('admin_persona_description', '备注')}>
              <TextInput value={draft.description} onChange={(v) => setDraft({ ...draft, description: v })} />
            </Field>
            <Field label={t('admin_persona_prompt', '系统提示词')}>
              <TextArea
                value={draft.system_prompt}
                onChange={(v) => setDraft({ ...draft, system_prompt: v })}
                rows={14}
                mono
                placeholder={t('admin_persona_prompt_placeholder', '设定角色的身份、性格、说话风格……')}
              />
            </Field>
          </div>
        )}
      </AdminModal>
    </div>
  );
}
