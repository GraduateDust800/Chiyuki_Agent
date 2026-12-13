import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Button } from '@heroui/react';
import { useAuth } from '../../store/AuthContext';
import { avatarUrl } from '../../lib/auth';
import { t } from '../../lib/i18n';
import { showToast } from '../../lib/toast';
import { ProfileModal } from './ProfileModal';

const ICON_PROPS = {
  width: 14,
  height: 14,
  viewBox: '0 0 24 24',
  fill: 'none',
  stroke: 'currentColor',
  strokeWidth: 2,
  strokeLinecap: 'round' as const,
  strokeLinejoin: 'round' as const,
  className: 'shrink-0 opacity-70',
};

function GearIcon(): ReactNode {
  return (
    <svg {...ICON_PROPS}>
      <circle cx="12" cy="12" r="3" />
      <path d="M19.4 15a1.65 1.65 0 00.33 1.82l.06.06a2 2 0 11-2.83 2.83l-.06-.06a1.65 1.65 0 00-1.82-.33 1.65 1.65 0 00-1 1.51V21a2 2 0 11-4 0v-.09a1.65 1.65 0 00-1-1.51 1.65 1.65 0 00-1.82.33l-.06.06a2 2 0 11-2.83-2.83l.06-.06a1.65 1.65 0 00.33-1.82 1.65 1.65 0 00-1.51-1H3a2 2 0 110-4h.09a1.65 1.65 0 001.51-1 1.65 1.65 0 00-.33-1.82l-.06-.06a2 2 0 112.83-2.83l.06.06a1.65 1.65 0 001.82.33H9a1.65 1.65 0 001-1.51V3a2 2 0 114 0v.09a1.65 1.65 0 001 1.51 1.65 1.65 0 001.82-.33l.06-.06a2 2 0 112.83 2.83l-.06.06a1.65 1.65 0 00-.33 1.82V9a1.65 1.65 0 001.51 1H21a2 2 0 110 4h-.09a1.65 1.65 0 00-1.51 1z" />
    </svg>
  );
}

function KeyIcon(): ReactNode {
  return (
    <svg {...ICON_PROPS}>
      <path d="M21 2l-2 2m-7.61 7.61a5.5 5.5 0 11-7.778 7.778 5.5 5.5 0 017.777-7.777z" />
      <path d="M15.5 7.5l3 3L22 7l-3-3" />
    </svg>
  );
}

function LogoutIcon(): ReactNode {
  return (
    <svg {...ICON_PROPS}>
      <path d="M9 21H5a2 2 0 01-2-2V5a2 2 0 012-2h4" />
      <polyline points="16 17 21 12 16 7" />
      <line x1="21" y1="12" x2="9" y2="12" />
    </svg>
  );
}

export function AccountMenu(): ReactNode {
  const { account, isAdmin, logout, changePassword } = useAuth();
  const [open, setOpen] = useState(false);
  const [profileOpen, setProfileOpen] = useState(false);
  const [pwdOpen, setPwdOpen] = useState(false);
  const [oldPwd, setOldPwd] = useState('');
  const [newPwd, setNewPwd] = useState('');
  const [confirmPwd, setConfirmPwd] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [avatarBroken, setAvatarBroken] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  const avatarSrc = avatarUrl(account);

  useEffect(() => {
    setAvatarBroken(false);
  }, [avatarSrc]);

  useEffect(() => {
    if (!open) return;
    const dismiss = (e: MouseEvent) => {
      if (rootRef.current && rootRef.current.contains(e.target as Node)) return;
      setOpen(false);
    };
    document.addEventListener('mousedown', dismiss);
    return () => document.removeEventListener('mousedown', dismiss);
  }, [open]);

  if (!account) return null;

  const label = account.display_name || account.username;
  const initial = label.slice(0, 1).toUpperCase();
  // Legacy (accounts disabled) sessions have no uid, so there is nothing in the
  // account store to attach an avatar or display name to.
  const canEditProfile = !!account.uid;

  const submitPassword = async () => {
    setError('');
    if (newPwd.length < 6) {
      setError(t('auth_password_too_short', '密码至少 6 位'));
      return;
    }
    if (newPwd !== confirmPwd) {
      setError(t('auth_password_mismatch', '两次输入的密码不一致'));
      return;
    }
    setBusy(true);
    try {
      const result = await changePassword(oldPwd, newPwd);
      if (!result.ok) {
        setError(result.error || t('auth_failed', '修改失败'));
        return;
      }
      setPwdOpen(false);
      setOldPwd('');
      setNewPwd('');
      setConfirmPwd('');
      showToast(t('auth_password_changed', '密码已修改'), 'success');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div ref={rootRef} className="relative border-t border-separator px-2 py-2">
      <button
        type="button"
        className="flex w-full items-center gap-2 rounded-xl px-2 py-2 text-left transition hover:bg-surface-hover"
        onClick={() => setOpen((v) => !v)}
        title={t('auth_account', '账号')}
      >
        <span className="flex h-7 w-7 shrink-0 items-center justify-center overflow-hidden rounded-lg bg-accent-soft text-xs font-semibold text-accent-soft-foreground">
          {avatarSrc && !avatarBroken ? (
            <img
              src={avatarSrc}
              alt={label}
              className="h-full w-full object-cover"
              onError={() => setAvatarBroken(true)}
            />
          ) : (
            initial
          )}
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-xs font-medium">{label}</span>
          <span className="block truncate text-[10px] text-muted">
            {isAdmin ? t('auth_role_admin', '管理员') : t('auth_role_user', '普通用户')}
          </span>
        </span>
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="text-muted">
          <polyline points={open ? '6 15 12 9 18 15' : '6 9 12 15 18 9'} />
        </svg>
      </button>

      {open && (
        <div className="animate-menu-pop-down absolute bottom-[52px] left-2 right-2 z-[120] overflow-hidden rounded-xl border border-border bg-overlay py-1 shadow-[var(--overlay-shadow)]">
          <div className="px-3 py-1.5 text-[11px] text-muted">@{account.username}</div>
          {canEditProfile && (
            <button
              type="button"
              className="flex w-full items-center gap-2 px-3 py-1.5 text-left text-sm transition hover:bg-surface-hover"
              onClick={() => {
                setOpen(false);
                setProfileOpen(true);
              }}
            >
              <GearIcon />
              {t('auth_profile', '设置')}
            </button>
          )}
          <button
            type="button"
            className="flex w-full items-center gap-2 px-3 py-1.5 text-left text-sm transition hover:bg-surface-hover"
            onClick={() => {
              setOpen(false);
              setPwdOpen(true);
            }}
          >
            <KeyIcon />
            {t('auth_change_password', '修改密码')}
          </button>
          <button
            type="button"
            className="flex w-full items-center gap-2 px-3 py-1.5 text-left text-sm text-danger transition hover:bg-danger-soft"
            onClick={async () => {
              setOpen(false);
              await logout();
            }}
          >
            <LogoutIcon />
            {t('auth_logout', '退出登录')}
          </button>
        </div>
      )}

      {profileOpen && <ProfileModal open={profileOpen} onClose={() => setProfileOpen(false)} />}

      {pwdOpen && (
        <div className="fixed inset-0 z-[200] flex items-center justify-center bg-black/40 p-4">
          <div className="w-full max-w-sm rounded-2xl border border-border bg-surface p-5 shadow-xl">
            <h3 className="mb-3 text-sm font-semibold">{t('auth_change_password', '修改密码')}</h3>
            <div className="flex flex-col gap-2">
              <input
                type="password"
                autoComplete="current-password"
                className="rounded-lg border border-border bg-field px-3 py-2 text-sm outline-none focus:border-accent"
                placeholder={t('auth_old_password', '当前密码')}
                value={oldPwd}
                onChange={(e) => setOldPwd(e.target.value)}
              />
              <input
                type="password"
                autoComplete="new-password"
                className="rounded-lg border border-border bg-field px-3 py-2 text-sm outline-none focus:border-accent"
                placeholder={t('auth_new_password', '新密码（至少 6 位）')}
                value={newPwd}
                onChange={(e) => setNewPwd(e.target.value)}
              />
              <input
                type="password"
                autoComplete="new-password"
                className="rounded-lg border border-border bg-field px-3 py-2 text-sm outline-none focus:border-accent"
                placeholder={t('auth_password_confirm', '确认密码')}
                value={confirmPwd}
                onChange={(e) => setConfirmPwd(e.target.value)}
              />
              {error && <p className="text-xs text-danger">{error}</p>}
            </div>
            <div className="mt-4 flex justify-end gap-2">
              <Button variant="tertiary" size="sm" onPress={() => setPwdOpen(false)}>
                {t('cancel', '取消')}
              </Button>
              <Button size="sm" isDisabled={busy} onPress={submitPassword}>
                {t('save', '保存')}
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
