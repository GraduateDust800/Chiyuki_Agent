import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { useApp } from '../../store/AppContext';
import { t } from '../../lib/i18n';

interface CompanionSettings {
  enabled: boolean;
  sleep_enabled: boolean;
  sleep_start: string;
  sleep_end: string;
  proactive_enabled: boolean;
  proactive_min_minutes: number;
  proactive_max_minutes: number;
  proactive_reply_timeout_minutes: number;
  templates: string[];
}

interface CompanionState {
  success: boolean;
  error?: string;
  settings: CompanionSettings;
  mode: string;
  enabled: boolean;
  sleeping: boolean;
  awaiting_reply: boolean;
  web_available: boolean;
}

const API = '/api/plugin-api/waifu_mode';

export function CompanionPanel(): ReactNode {
  const { sessions, currentSessionId, setMode } = useApp();
  const [state, setState] = useState<CompanionState | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [instruction, setInstruction] = useState('');
  const [panelView, setPanelView] = useState<'open' | 'collapsed' | 'hidden'>(() => {
    try {
      const saved = localStorage.getItem(`companion-panel:${currentSessionId ?? ''}`);
      if (saved === 'collapsed' || saved === 'hidden') return saved;
    } catch { /* Storage may be unavailable in private browsing. */ }
    return 'open';
  });
  const session = sessions.find((item) => item.id === currentSessionId);

  const setView = (view: 'open' | 'collapsed' | 'hidden') => {
    setPanelView(view);
    try { localStorage.setItem(`companion-panel:${currentSessionId ?? ''}`, view); } catch { /* Optional preference. */ }
  };

  useEffect(() => {
    try {
      const saved = localStorage.getItem(`companion-panel:${currentSessionId ?? ''}`);
      setPanelView(saved === 'collapsed' || saved === 'hidden' ? saved : 'open');
    } catch { setPanelView('open'); }
  }, [currentSessionId]);

  const load = useCallback(async () => {
    if (!currentSessionId) return;
    try {
      const response = await fetch(`${API}/session_state?session_id=${encodeURIComponent(currentSessionId)}`);
      const data = await response.json();
      if (!response.ok || !data.success) throw new Error(data.error || '加载失败');
      setState(data);
      setError('');
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  }, [currentSessionId]);

  useEffect(() => { void load(); }, [load]);

  const save = async (patch: Partial<CompanionSettings> & { enabled?: boolean }) => {
    if (!currentSessionId || !state) return;
    setBusy(true);
    try {
      const response = await fetch(`${API}/session_save`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: currentSessionId, settings: patch,
          enabled: patch.enabled ?? state.enabled }),
      });
      const data = await response.json();
      if (!data.success) throw new Error(data.error || '保存失败');
      await load();
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally { setBusy(false); }
  };

  const speak = async () => {
    if (!currentSessionId) return;
    setBusy(true);
    try {
      const response = await fetch(`${API}/session_trigger`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: currentSessionId, instruction }),
      });
      const data = await response.json();
      if (!data.success) throw new Error(data.error || '发送失败');
      setInstruction('');
      await load();
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally { setBusy(false); }
  };

  if (!currentSessionId) return null;
  if (panelView === 'hidden') {
    return (
      <div className="mx-4 mb-3 flex justify-end sm:mx-6">
        <button onClick={() => setView('collapsed')}
          className="rounded-full border border-separator/70 bg-surface/70 px-3 py-1.5 text-[11px] text-muted transition hover:bg-accent-soft/50 hover:text-foreground">
          🌙 {t('waifu_panel_show', '显示陪伴设置')}
        </button>
      </div>
    );
  }
  if (state && state.mode !== 'waifu') {
    return (
      <section className="mx-4 mb-4 rounded-2xl border border-separator/70 bg-surface/70 p-4 sm:mx-6">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-sm font-semibold"><span>🌙</span>{t('waifu_title', '陪伴模式')}</div>
          <PanelButtons view={panelView} setView={setView} />
        </div>
        {panelView === 'open' && <>
          <p className="mt-1 text-xs leading-6 text-muted">{t('waifu_web_intro', '让 AI 记住作息，在清醒时主动关心你；睡前留言会保留，醒来后继续聊天。')}</p>
          <button onClick={() => setMode('waifu')} disabled={busy}
            className="mt-3 rounded-xl bg-accent px-3 py-2 text-xs font-medium text-accent-foreground disabled:opacity-50">
            {t('waifu_web_enable_mode', '切换到陪伴模式')}
          </button>
        </>}
      </section>
    );
  }

  const settings = state?.settings;
  return (
    <section className="mx-4 mb-4 overflow-hidden rounded-2xl border border-separator/70 bg-surface/70 shadow-sm sm:mx-6">
      <header className="flex items-center justify-between gap-2 px-4 py-3">
        <div><div className="flex items-center gap-2 text-sm font-semibold"><span>🌙</span>{t('waifu_title', '陪伴模式')}<span className="text-[10px] font-normal text-muted">{session?.name}</span></div>
          <p className="mt-0.5 text-[11px] text-muted">{state?.sleeping ? t('waifu_sleeping', '睡觉中 · 只记录消息') : state?.awaiting_reply ? t('waifu_waiting', '等待你的回复') : t('waifu_awake', '清醒 · 主动陪伴已就绪')}</p>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <button role="switch" aria-checked={state?.enabled || false} disabled={busy || !state}
            onClick={() => void save({ enabled: !state?.enabled })}
            className={`relative h-6 w-11 rounded-full transition ${state?.enabled ? 'bg-accent' : 'bg-border'}`}>
            <span className={`absolute top-0.5 h-5 w-5 rounded-full bg-white shadow transition-all ${state?.enabled ? 'left-[22px]' : 'left-0.5'}`} />
          </button>
          <PanelButtons view={panelView} setView={setView} />
        </div>
      </header>
      {panelView === 'open' && <>
      {error && <div className="px-4 py-2 text-xs text-red-500">{error}</div>}
      {!state || !settings ? <div className="px-4 py-5 text-xs text-muted">{t('loading', '加载中…')}</div> : (
        <div className="grid gap-4 p-4 md:grid-cols-2">
          <div className="space-y-3">
            <label className="flex items-center justify-between text-xs">{t('waifu_sleep_schedule', '睡眠作息')}
              <input type="checkbox" checked={settings.sleep_enabled} disabled={busy}
                onChange={(event) => void save({ sleep_enabled: event.target.checked })} />
            </label>
            <div className="flex items-center gap-2 text-xs text-muted">
              <input aria-label={t('waifu_sleep_start', '入睡时间')} type="time" value={settings.sleep_start} disabled={busy || !settings.sleep_enabled}
                onChange={(event) => void save({ sleep_start: event.target.value })}
                className="rounded-lg border border-border bg-surface px-2 py-1.5 text-foreground" />
              <span>→</span>
              <input aria-label={t('waifu_sleep_end', '起床时间')} type="time" value={settings.sleep_end} disabled={busy || !settings.sleep_enabled}
                onChange={(event) => void save({ sleep_end: event.target.value })}
                className="rounded-lg border border-border bg-surface px-2 py-1.5 text-foreground" />
            </div>
            <label className="flex items-center justify-between text-xs">{t('waifu_proactive', '自动主动消息')}
              <input type="checkbox" checked={settings.proactive_enabled} disabled={busy}
                onChange={(event) => void save({ proactive_enabled: event.target.checked })} />
            </label>
            <div className="grid grid-cols-2 gap-2 text-[11px] text-muted">
              <label>{t('waifu_interval_min', '最短间隔（分钟）')}<input type="number" min={5} max={1440} value={settings.proactive_min_minutes} disabled={busy}
                onChange={(event) => void save({ proactive_min_minutes: Number(event.target.value) })}
                className="mt-1 w-full rounded-lg border border-border bg-surface px-2 py-1.5 text-foreground" /></label>
              <label>{t('waifu_interval_max', '最长间隔（分钟）')}<input type="number" min={5} max={1440} value={settings.proactive_max_minutes} disabled={busy}
                onChange={(event) => void save({ proactive_max_minutes: Number(event.target.value) })}
                className="mt-1 w-full rounded-lg border border-border bg-surface px-2 py-1.5 text-foreground" /></label>
            </div>
            <label className="block text-[11px] text-muted">{t('waifu_reply_timeout', '未回复后暂停（分钟）')}
              <input type="number" min={5} max={10080} value={settings.proactive_reply_timeout_minutes} disabled={busy}
                onChange={(event) => void save({ proactive_reply_timeout_minutes: Number(event.target.value) })}
                className="mt-1 w-full rounded-lg border border-border bg-surface px-2 py-1.5 text-foreground" />
            </label>
            <p className="rounded-xl bg-accent-soft/50 p-2.5 text-[11px] leading-5 text-muted">{t('waifu_timeout_hint', '主动消息发出后，如果超时没有收到你的回复，就会停止主动消息；你再次回复后才恢复。')}</p>
          </div>
          <div className="space-y-2">
            <label className="text-xs font-medium">{t('waifu_templates', '主动消息提示词模板')}</label>
            <textarea value={settings.templates.join('\n---\n')} disabled={busy} rows={7}
              onChange={(event) => void save({ templates: event.target.value.split('\n---\n').map((item) => item.trim()).filter(Boolean) })}
              className="w-full resize-y rounded-xl border border-border bg-surface p-2.5 text-xs leading-6 text-foreground" />
            <p className="text-[11px] leading-5 text-muted">{t('waifu_placeholder_hint', '每行一个模板，用 --- 分隔。支持 {{date}}、{{time}}、{{day_period}}、{{user_name}}、{{last_user_message}}。模板指导 AI 生成它自己的消息。')}</p>
            <label className="block text-xs font-medium">{t('waifu_manual_prompt', '现在发起（可指定模板）')}
              <textarea value={instruction} onChange={(event) => setInstruction(event.target.value)} rows={2}
                placeholder={t('waifu_manual_placeholder', '留空随机抽取；也可输入指定提示词')}
                className="mt-1 w-full rounded-xl border border-border bg-surface p-2.5 text-xs text-foreground" />
            </label>
            <button onClick={() => void speak()} disabled={busy || !state.enabled || state.sleeping}
              className="w-full rounded-xl bg-accent px-3 py-2 text-xs font-medium text-accent-foreground disabled:opacity-40">
              {t('waifu_speak_now', '让 AI 现在主动说一句')}
            </button>
          </div>
        </div>
      )}
      </>}
    </section>
  );
}

type PanelView = 'open' | 'collapsed' | 'hidden';

function PanelButtons({ view, setView }: { view: PanelView; setView: (view: PanelView) => void }): ReactNode {
  return (
    <div className="flex items-center gap-1">
      <button aria-label={view === 'open' ? t('waifu_panel_collapse', '收起陪伴设置') : t('waifu_panel_expand', '展开陪伴设置')}
        title={view === 'open' ? t('waifu_panel_collapse', '收起陪伴设置') : t('waifu_panel_expand', '展开陪伴设置')}
        onClick={() => setView(view === 'open' ? 'collapsed' : 'open')}
        className="rounded-lg px-1.5 py-1 text-xs text-muted transition hover:bg-accent-soft/50 hover:text-foreground">
        <span className={`inline-block transition-transform ${view === 'open' ? 'rotate-180' : ''}`}>⌃</span>
      </button>
      <button aria-label={t('waifu_panel_hide', '隐藏陪伴设置')} title={t('waifu_panel_hide', '隐藏陪伴设置')}
        onClick={() => setView('hidden')}
        className="rounded-lg px-1.5 py-1 text-xs text-muted transition hover:bg-accent-soft/50 hover:text-foreground">×</button>
    </div>
  );
}
