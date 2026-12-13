import { useState, type ReactNode } from 'react';
import { Button } from '@heroui/react';
import { useApp } from '../../store/AppContext';
import { t } from '../../lib/i18n';
import type { AskCardData } from '../../types';
import { Markdown } from './Markdown';

export function AskCard({ ask }: { ask: AskCardData }): ReactNode {
  const { sendAskAnswer } = useApp();
  const [typed, setTyped] = useState('');
  const [selected, setSelected] = useState<number[]>([]);

  const finish = (answer: string) => {
    if (ask.answered) return;
    sendAskAnswer(ask.id, answer);
  };

  const submit = () => {
    const parts = selected.map((i) => ask.options[i]);
    const raw = typed.trim();
    if (raw) {
      raw.split(/[,，、\s]+/).forEach((tok) => {
        const token = tok.trim();
        if (!token) return;
        const idx = parseInt(token, 10);
        if (/^\d+$/.test(token) && idx >= 1 && idx <= ask.options.length) {
          parts.push(ask.options[idx - 1]);
        } else {
          parts.push(token);
        }
      });
    }
    if (!parts.length) return;
    finish(parts.join('、'));
  };

  return (
    <div className="my-2 rounded-2xl border border-accent/40 bg-accent-soft/40 p-3 shadow-sm">
      <div className="mb-2 flex items-start gap-2">
        <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-accent text-xs text-accent-foreground">
          ?
        </span>
        {/* The question comes from the model, so it can carry Markdown and
            newlines — render it instead of showing the raw syntax. */}
        <div className="ask-question min-w-0 flex-1 text-sm">
          <Markdown text={ask.question} />
        </div>
      </div>

      {ask.options.length > 0 && (
        <div className="mb-2 flex flex-wrap gap-2">
          {ask.options.map((opt, i) => {
            const isSelected = selected.includes(i);
            return (
              <button
                key={i}
                type="button"
                disabled={ask.answered}
                onClick={() => {
                  if (ask.answered) return;
                  if (ask.multi) {
                    setSelected((prev) => (prev.includes(i) ? prev.filter((x) => x !== i) : [...prev, i]));
                  } else {
                    finish(opt);
                  }
                }}
                className={`whitespace-pre-wrap rounded-lg border px-3 py-1.5 text-left text-sm transition ${
                  isSelected ? 'border-accent bg-accent text-accent-foreground' : 'border-border bg-field hover:bg-surface-hover'
                }`}
              >
                {opt}
              </button>
            );
          })}
        </div>
      )}

      <div className="flex items-center gap-2">
        <input
          className="min-w-0 flex-1 rounded-lg border border-border bg-field px-3 py-1.5 text-sm outline-none focus:border-accent"
          disabled={ask.answered}
          value={typed}
          placeholder={
            ask.multi
              ? t('ask_placeholder_multi', '可多选，也可直接输入回答')
              : t('ask_placeholder', '直接输入回答，或点击上方选项')
          }
          onChange={(e) => setTyped(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault();
              submit();
            }
          }}
        />
        <Button size="sm" isDisabled={ask.answered} onPress={submit}>
          {t('ask_submit', '发送')}
        </Button>
      </div>

      {ask.answered && ask.answer && (
        <div className="mt-2 whitespace-pre-wrap text-xs text-muted">
          {t('ask_answered', '已回答')}: {ask.answer}
        </div>
      )}
    </div>
  );
}
