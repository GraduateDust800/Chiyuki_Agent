import { forwardRef, useEffect, useImperativeHandle, useState, type ReactNode } from 'react';
import { t } from '../../lib/i18n';
import { useAuth } from '../../store/AuthContext';

export interface PaneHandle {
  save: () => void;
  reset: () => void;
}

type ThinkingMode = 'summary' | 'raw';

export const GeneralPane = forwardRef<PaneHandle, { onStatus: (msg: string, kind?: string) => void }>(
  function GeneralPane({ onStatus }, ref): ReactNode {
    const { account } = useAuth();
    const [username, setUsername] = useState('');
    const [thinking, setThinking] = useState<ThinkingMode>('summary');
    const [queueMax, setQueueMax] = useState('5');
    const [queueBatch, setQueueBatch] = useState(true);

    const load = async () => {
      try {
        const res = await fetch('/api/settings/general');
        const data = await res.json();
        if (data.success) {
          setUsername(data.web_username || '');
          setThinking(data.thinking_summarize ? 'summary' : 'raw');
          setQueueMax(String(data.queue_max ?? 5));
          setQueueBatch(data.queue_batch !== false);
        }
      } catch {
        /* keep */
      }
      onStatus('');
    };

    useEffect(() => {
      load();
      // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    useImperativeHandle(ref, () => ({
      save: async () => {
        onStatus(t('settings_saving', 'Saving...'));
        try {
          const res = await fetch('/api/settings/general', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              web_username: username.trim(),
              thinking_summarize: thinking === 'summary',
              queue_max: Number(queueMax) || 5,
              queue_batch: queueBatch,
            }),
          });
          const data = await res.json();
          if (!data.success) {
            onStatus(data.error || 'save failed', 'err');
            return;
          }
          setUsername(data.web_username || '');
          setQueueMax(String(data.queue_max ?? 5));
          setQueueBatch(data.queue_batch !== false);
          onStatus(
            `${t('settings_saved', 'Saved')} · ${
              data.thinking_summarize ? t('settings_thinking_summary', 'Summary') : t('settings_thinking_raw', 'Raw')
            }`,
            'ok',
          );
        } catch (e) {
          onStatus(String(e), 'err');
        }
      },
      reset: () => {
        load();
        onStatus(t('settings_reset_done', 'Changes discarded'));
      },
    }));

    return (
      <div className="mx-auto flex max-w-2xl flex-col gap-4 p-3 sm:p-5">
        <div className="text-sm font-semibold">{t('settings_general_title', 'General Settings')}</div>
        <div className="flex flex-col gap-4 rounded-xl border border-border bg-surface p-4">
          <label className="flex flex-col gap-1.5">
            <span className="text-xs font-medium">
              {t('settings_general_username', 'WebUI Username')}
            </span>
            <input
              className="rounded-lg border border-border bg-field px-3 py-2 text-sm outline-none focus:border-accent disabled:opacity-60"
              value={account ? account.username : username}
              disabled={!!account}
              placeholder={t('settings_general_username_placeholder', 'Enter the name you use in the WebUI')}
              onChange={(e) => setUsername(e.target.value)}
            />
            <span className="text-[11px] text-muted">
              {account
                ? t(
                    'settings_general_username_account_hint',
                    '已启用登录账号：AI 使用当前账号名区分记忆，此处不再生效。',
                  )
                : t('settings_general_username_hint', 'The AI uses this name to distinguish and record your memories.')}
            </span>
          </label>

          <div className="flex flex-col gap-1.5">
            <span className="text-xs font-medium">{t('settings_general_thinking', 'Thinking display')}</span>
            <div className="flex gap-1 rounded-lg border border-border p-1">
              {(['summary', 'raw'] as ThinkingMode[]).map((mode) => (
                <button
                  key={mode}
                  type="button"
                  className={`flex-1 rounded-md px-3 py-1.5 text-sm transition ${
                    thinking === mode ? 'bg-accent text-accent-foreground' : 'text-muted hover:bg-surface-hover'
                  }`}
                  onClick={() => setThinking(mode)}
                >
                  {mode === 'summary'
                    ? t('settings_thinking_summary', 'Summary')
                    : t('settings_thinking_raw', 'Raw')}
                </button>
              ))}
            </div>
            <span className="text-[11px] text-muted">
              {t('settings_general_thinking_hint', 'Summary: compress thinking with a summarizer model.')}
            </span>
          </div>

          <label className="flex flex-col gap-1.5">
            <span className="text-xs font-medium">{t('settings_queue_max', 'Queue limit')}</span>
            <input
              type="number"
              min={1}
              max={20}
              className="w-28 rounded-lg border border-border bg-field px-3 py-2 text-sm outline-none focus:border-accent"
              value={queueMax}
              onChange={(e) => setQueueMax(e.target.value)}
            />
            <span className="text-[11px] text-muted">
              {t('settings_queue_max_hint', 'How many messages may wait while the agent is busy (1-20).')}
            </span>
          </label>

          <div className="flex flex-col gap-1.5">
            <span className="text-xs font-medium">{t('settings_queue_batch', 'Send queued messages together')}</span>
            <div className="flex gap-1 rounded-lg border border-border p-1">
              {[true, false].map((value) => (
                <button
                  key={String(value)}
                  type="button"
                  className={`flex-1 rounded-md px-3 py-1.5 text-sm transition ${
                    queueBatch === value ? 'bg-accent text-accent-foreground' : 'text-muted hover:bg-surface-hover'
                  }`}
                  onClick={() => setQueueBatch(value)}
                >
                  {value
                    ? t('settings_queue_batch_on', 'Merge into one')
                    : t('settings_queue_batch_off', 'One by one')}
                </button>
              ))}
            </div>
            <span className="text-[11px] text-muted">
              {t('settings_queue_batch_hint', 'Off: queued messages are sent in order, one turn each.')}
            </span>
          </div>
        </div>
      </div>
    );
  },
);
