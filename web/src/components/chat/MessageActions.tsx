import { useEffect, useRef, useState, type ReactNode } from 'react';
import { useApp } from '../../store/AppContext';
import { t } from '../../lib/i18n';
import { showToast } from '../../lib/toast';
import { writeClipboard } from '../../lib/clipboard';
import { downloadText, fileStamp } from '../../lib/transcript';

const COPY_ICON = (
  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
    <rect x="9" y="9" width="13" height="13" rx="2" ry="2" />
    <path d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1" />
  </svg>
);

const CHECK_ICON = (
  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
    <polyline points="20 6 9 17 4 12" />
  </svg>
);

const REGENERATE_ICON = (
  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
    <polyline points="23 4 23 10 17 10" />
    <polyline points="1 20 1 14 7 14" />
    <path d="M3.51 9a9 9 0 0114.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0020.49 15" />
  </svg>
);

const EDIT_ICON = (
  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
    <path d="M12 20h9" />
    <path d="M16.5 3.5a2.12 2.12 0 013 3L7 19l-4 1 1-4z" />
  </svg>
);

const MORE_ICON = (
  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
    <line x1="3" y1="6" x2="21" y2="6" />
    <line x1="3" y1="12" x2="21" y2="12" />
    <line x1="3" y1="18" x2="21" y2="18" />
  </svg>
);

function IconButton({
  title,
  onClick,
  disabled,
  children,
}: {
  title: string;
  onClick?: (e: React.MouseEvent<HTMLButtonElement>) => void;
  disabled?: boolean;
  children: ReactNode;
}): ReactNode {
  return (
    <button
      type="button"
      title={title}
      aria-label={title}
      disabled={disabled}
      onClick={onClick}
      className="flex h-8 w-8 items-center justify-center rounded-lg text-muted transition hover:bg-surface-hover hover:text-foreground disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent disabled:hover:text-muted md:h-7 md:w-7"
    >
      {children}
    </button>
  );
}

function MenuItem({ label, onClick, disabled }: { label: string; onClick: () => void; disabled?: boolean }): ReactNode {
  return (
    <button
      type="button"
      disabled={disabled}
      onClick={onClick}
      className="flex w-full items-center gap-2 px-3 py-1.5 text-left text-sm transition hover:bg-surface-hover disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent"
    >
      {label}
    </button>
  );
}

export function MessageActions({
  text,
  variant = 'assistant',
  canRegenerate = false,
  onRegenerate,
  onEdit,
  promptText,
  alwaysVisible = false,
}: {
  text: string;
  /** ``user`` shows copy + edit, ``assistant`` copy + regenerate + more. */
  variant?: 'user' | 'assistant';
  canRegenerate?: boolean;
  onRegenerate?: () => void;
  onEdit?: () => void;
  promptText?: string;
  /** Keep the row visible (last message / touch screens). */
  alwaysVisible?: boolean;
}): ReactNode {
  const { setComposerDraft, createNewSession, currentWorkspaceId } = useApp();
  const [copied, setCopied] = useState(false);
  const [menu, setMenu] = useState<{ right: number; top?: number; bottom?: number; placement: 'up' | 'down' } | null>(null);
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!menu) return;
    const dismiss = (e: MouseEvent) => {
      if (menuRef.current && menuRef.current.contains(e.target as Node)) return;
      setMenu(null);
    };
    document.addEventListener('mousedown', dismiss);
    return () => document.removeEventListener('mousedown', dismiss);
  }, [menu]);

  const handleCopy = async () => {
    await writeClipboard(text);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };

  const handleExport = () => {
    downloadText(
      `chiyuki-reply-${fileStamp()}.md`,
      text,
      'text/markdown;charset=utf-8',
    );
  };

  const openMenu = (e: React.MouseEvent<HTMLButtonElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    // Keep the 180px menu on screen no matter where the trigger sits.
    const right = Math.max(8, Math.min(window.innerWidth - rect.right, window.innerWidth - 188));
    if (rect.top >= 208) {
      setMenu({ right, bottom: window.innerHeight - rect.top + 4, placement: 'up' });
    } else {
      setMenu({ right, top: rect.bottom + 4, placement: 'down' });
    }
  };

  return (
    <div
      className={`hover-reveal flex items-center gap-0.5 text-muted ${alwaysVisible ? 'is-always' : ''}`}
    >
      {text ? (
        <IconButton title={t('copy_message', 'Copy')} onClick={handleCopy}>
          {copied ? <span className="text-success">{CHECK_ICON}</span> : COPY_ICON}
        </IconButton>
      ) : null}

      {variant === 'user' ? (
        <IconButton title={t('edit_message', 'Edit message')} onClick={onEdit} disabled={!onEdit}>
          {EDIT_ICON}
        </IconButton>
      ) : (
        <>
          <IconButton
            title={t('regenerate', 'Regenerate')}
            disabled={!canRegenerate}
            onClick={onRegenerate}
          >
            {REGENERATE_ICON}
          </IconButton>
          <IconButton title={t('more_options', 'More options')} onClick={openMenu}>
            {MORE_ICON}
          </IconButton>
        </>
      )}

      {menu && (
        <div
          ref={menuRef}
          className={`fixed z-[120] w-[180px] overflow-hidden rounded-xl border border-border bg-overlay py-1 shadow-[var(--overlay-shadow)] ${
            menu.placement === 'up' ? 'animate-menu-pop-up' : 'animate-menu-pop-down'
          }`}
          style={menu.placement === 'up' ? { bottom: menu.bottom, right: menu.right } : { top: menu.top, right: menu.right }}
        >
          <MenuItem
            label={t('menu_branch', 'Branch')}
            onClick={() => {
              setMenu(null);
              createNewSession(currentWorkspaceId);
              // Carry the prompt that produced this reply into the new chat so
              // the branch can actually continue from the same place.
              setComposerDraft(promptText || text);
              showToast(t('menu_branch_done', 'Branch created'), 'success');
            }}
          />
          <MenuItem
            label={t('menu_copy_new_chat', 'Copy as new conversation')}
            onClick={() => {
              setMenu(null);
              createNewSession(currentWorkspaceId);
              setComposerDraft(text);
              showToast(t('menu_new_chat_done', 'New conversation created'), 'success');
            }}
          />
          <div className="my-1 border-t border-separator" />
          <MenuItem
            label={t('menu_save', 'Save')}
            onClick={async () => {
              setMenu(null);
              await writeClipboard(text);
              showToast(t('menu_saved', 'Saved to clipboard'), 'success');
            }}
          />
          <MenuItem
            label={t('menu_export', 'Export')}
            onClick={() => {
              setMenu(null);
              handleExport();
            }}
          />
        </div>
      )}
    </div>
  );
}
