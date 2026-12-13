import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { Button, Spinner } from '@heroui/react';
import { getLang, t } from '../../lib/i18n';
import { confirmDialog } from '../../lib/confirm';
import { parseTags } from '../../lib/files';
import type { MemoryItem } from '../../types';

type Tab = 'atoms' | 'persistent';

type PersonaInfo = {
  key: string;
  total: number;
  active?: boolean;
};

const TYPES = ['factual', 'episodic', 'preference', 'emotion', 'relational', 'planned'];

// The i18n bundle is injected at page load; keep a language-aware fallback so
// the "current persona" marker reads correctly even before the server has
// reloaded a freshly added translation key.
function currentPersonaLabel(): string {
  return t(
    'settings_memory_persona_current',
    getLang().startsWith('zh') ? '当前' : 'current',
  );
}

export function MemoryPane({ onStatus }: { onStatus: (msg: string, kind?: string) => void }): ReactNode {
  const [tab, setTab] = useState<Tab>('atoms');
  const [items, setItems] = useState<MemoryItem[]>([]);
  const [enabled, setEnabled] = useState(true);
  const [loading, setLoading] = useState(false);
  const [query, setQuery] = useState('');
  const [content, setContent] = useState('');
  const [type, setType] = useState('factual');
  const [importance, setImportance] = useState(7);
  const [tags, setTags] = useState('');
  const [personas, setPersonas] = useState<PersonaInfo[]>([]);
  const [activePersona, setActivePersona] = useState('');
  // '' means "all personas". The filter must not silently jump to the active
  // persona on mount, otherwise the dropdown and the loaded list disagree.
  const [persona, setPersona] = useState('');
  // Monotonic id so a slow earlier request can never overwrite a newer result.
  const requestSeq = useRef(0);

  const loadPersonas = useCallback(async () => {
    try {
      const res = await fetch('/api/memory/personas');
      const data = await res.json();
      setPersonas(data.personas || []);
      setActivePersona(data.active || '');
    } catch {
      setPersonas([]);
      setActivePersona('');
    }
  }, []);

  useEffect(() => {
    loadPersonas();
  }, [loadPersonas]);

  const load = useCallback(
    async (which: Tab = tab) => {
      const seq = ++requestSeq.current;
      setLoading(true);
      try {
        const suffix = persona ? '&persona=' + encodeURIComponent(persona) : '';
        const url =
          which === 'atoms'
            ? '/api/memory/atoms?include_weak=true&limit=500&query=' +
              encodeURIComponent(query) + suffix
            : '/api/memory/persistent' + (persona ? '?persona=' + encodeURIComponent(persona) : '');
        const res = await fetch(url);
        const data = await res.json();
        if (seq !== requestSeq.current) return; // a newer request already won
        setItems(data.memories || []);
        setEnabled(data.enabled !== false);
      } catch {
        if (seq !== requestSeq.current) return;
        setItems([]);
      } finally {
        if (seq === requestSeq.current) setLoading(false);
      }
    },
    [tab, query, persona],
  );

  useEffect(() => {
    load(tab);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab, persona]);

  const add = async () => {
    const trimmed = content.trim();
    if (!trimmed) {
      onStatus(t('settings_memory_content_required', 'Content cannot be empty'), 'err');
      return;
    }
    const url = tab === 'atoms' ? '/api/memory/atoms' : '/api/memory/persistent';
    onStatus(t('settings_memory_adding', 'Adding...'));
    try {
      const res = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          content: trimmed,
          type,
          importance,
          tags: parseTags(tags),
          persona,
        }),
      });
      const data = await res.json();
      if (!data.success) {
        onStatus(data.error || t('settings_memory_add_failed', 'Add failed'), 'err');
        return;
      }
      setContent('');
      setTags('');
      const target = data.persona ? ` (${data.persona})` : '';
      onStatus(t('settings_memory_added', 'Added') + target, 'ok');
      loadPersonas();
      load(tab);
    } catch (e) {
      onStatus(String(e), 'err');
    }
  };

  const remove = async (m: MemoryItem) => {
    const ok = await confirmDialog({
      title: t('settings_memory_delete', 'Delete'),
      description: t('settings_memory_delete_confirm', 'Delete this memory? This cannot be undone.'),
      confirmLabel: t('settings_memory_delete', 'Delete'),
      danger: true,
    });
    if (!ok) return;
    try {
      const targetPersona = m.persona || persona;
      const suffix = targetPersona ? '?persona=' + encodeURIComponent(targetPersona) : '';
      const res =
        tab === 'atoms'
          ? await fetch('/api/memory/atoms/' + encodeURIComponent(m.atom_id || '') + suffix, { method: 'DELETE' })
          : await fetch('/api/memory/persistent', {
              method: 'DELETE',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ content: m.content, persona: targetPersona }),
            });
      const data = await res.json();
      if (!data.success) {
        onStatus(data.error || t('settings_memory_delete_failed', 'Delete failed'), 'err');
        return;
      }
      onStatus(t('settings_memory_deleted', 'Deleted'), 'ok');
      loadPersonas();
      load(tab);
    } catch (e) {
      onStatus(String(e), 'err');
    }
  };

  return (
    <div className="mx-auto flex h-full max-w-3xl flex-col gap-3 p-3 sm:p-5">
      <div className="text-sm font-semibold">{t('settings_memory_title', 'Memory Management')}</div>

      <div className="flex flex-wrap items-center gap-2">
        <div className="flex gap-1 rounded-lg border border-border p-1">
          {(['atoms', 'persistent'] as Tab[]).map((which) => (
            <button
              key={which}
              type="button"
              className={`rounded-md px-3 py-1.5 text-xs transition ${
                tab === which ? 'bg-accent text-accent-foreground' : 'text-muted hover:bg-surface-hover'
              }`}
              onClick={() => setTab(which)}
            >
              {which === 'atoms'
                ? t('settings_memory_atoms', 'Auto Memory')
                : t('settings_memory_persistent', 'Persistent Memory')}
            </button>
          ))}
        </div>
        <select
          className="rounded-lg border border-border bg-field px-2 py-1.5 text-xs outline-none focus:border-accent"
          value={persona}
          title={t('settings_memory_persona', 'Persona')}
          onChange={(e) => setPersona(e.target.value)}
        >
          <option value="">{t('settings_memory_persona_all', 'All personas')}</option>
          {personas.map((p) => (
            <option key={p.key} value={p.key}>
              {p.key} ({p.total}){p.key === activePersona
                ? ` · ${currentPersonaLabel()}`
                : ''}
            </option>
          ))}
        </select>
        <input
          className="min-w-0 basis-full rounded-lg border border-border bg-field px-3 py-1.5 text-sm outline-none focus:border-accent sm:basis-0 sm:flex-1"
          value={query}
          placeholder={t('settings_memory_search_placeholder', 'Search memories...')}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') load(tab);
          }}
        />
        <Button size="sm" variant="secondary" onPress={() => load(tab)}>
          {t('settings_memory_refresh', 'Refresh')}
        </Button>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto rounded-xl border border-border">
        {loading ? (
          <div className="flex h-40 items-center justify-center">
            <Spinner />
          </div>
        ) : !enabled ? (
          <div className="p-8 text-center text-sm text-muted">
            {t('settings_memory_not_enabled', 'Long-term memory plugin is not enabled')}
          </div>
        ) : items.length === 0 ? (
          <div className="p-8 text-center text-sm text-muted">{t('settings_memory_empty', 'No memories yet')}</div>
        ) : (
          items.map((m, i) => (
            <div key={m.atom_id || `${i}-${m.content.slice(0, 12)}`} className="flex items-start gap-3 border-b border-separator p-3 last:border-0">
              <div className="min-w-0 flex-1">
                <div className="text-sm">{m.content}</div>
                <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
                  <span>{String(m.type || 'unknown')}</span>
                  {m.importance != null && <span>★{m.importance}</span>}
                  {m.status && <span>{m.status}</span>}
                  {m.scope && <span>{m.scope}</span>}
                  {m.persona && (
                    <span className="rounded-full bg-default px-1.5 py-0.5">{m.persona}</span>
                  )}
                  {(m.tags || []).map((tag) => (
                    <span key={tag} className="rounded-full bg-default px-1.5 py-0.5">
                      {tag}
                    </span>
                  ))}
                </div>
              </div>
              <Button size="sm" variant="danger-soft" onPress={() => remove(m)}>
                {t('settings_memory_delete', 'Delete')}
              </Button>
            </div>
          ))
        )}
      </div>

      <div className="rounded-xl border border-border p-3">
        <textarea
          rows={2}
          className="w-full resize-none rounded-lg border border-border bg-field px-3 py-2 text-sm outline-none focus:border-accent"
          value={content}
          placeholder={t('settings_memory_new_placeholder', 'Add a new memory...')}
          onChange={(e) => setContent(e.target.value)}
        />
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <select
            className="rounded-lg border border-border bg-field px-2 py-1.5 text-sm outline-none focus:border-accent"
            value={type}
            onChange={(e) => setType(e.target.value)}
          >
            {TYPES.map((ty) => (
              <option key={ty} value={ty}>
                {ty}
              </option>
            ))}
          </select>
          <input
            type="number"
            min={1}
            max={10}
            title={t('settings_memory_importance', 'Importance')}
            className="w-16 rounded-lg border border-border bg-field px-2 py-1.5 text-sm outline-none focus:border-accent"
            value={importance}
            onChange={(e) => setImportance(Number(e.target.value) || 7)}
          />
          <input
            className="min-w-0 basis-full rounded-lg border border-border bg-field px-3 py-1.5 text-sm outline-none focus:border-accent sm:basis-0 sm:flex-1"
            value={tags}
            placeholder={t('settings_memory_tags_placeholder', 'Tags, comma-separated')}
            onChange={(e) => setTags(e.target.value)}
          />
          <Button size="sm" onPress={add}>
            {t('settings_memory_add', 'Add')}
          </Button>
        </div>
      </div>
    </div>
  );
}
