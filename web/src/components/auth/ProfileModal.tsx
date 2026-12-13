import { useEffect, useRef, useState, type ChangeEvent, type ReactNode } from 'react';
import { Button } from '@heroui/react';
import { useAuth } from '../../store/AuthContext';
import { avatarUrl } from '../../lib/auth';
import { t } from '../../lib/i18n';
import { showToast } from '../../lib/toast';

const MAX_AVATAR_BYTES = 2 * 1024 * 1024;
const ACCEPTED_TYPES = ['image/png', 'image/jpeg', 'image/gif', 'image/webp'];

/**
 * Self-service profile dialog opened from the account menu.
 *
 * Only touches the caller's own account: avatar and display name. The login
 * username and role stay read-only here (admins change those in the panel).
 */
export function ProfileModal({ open, onClose }: { open: boolean; onClose: () => void }): ReactNode {
  const { account, updateProfile, uploadAvatar, removeAvatar } = useAuth();
  const [name, setName] = useState('');
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [broken, setBroken] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  // Reset the form each time the dialog opens (not on every account refresh,
  // otherwise finishing an upload would wipe the pending state).
  useEffect(() => {
    if (!open) return;
    setName(account?.display_name || '');
    setFile(null);
    setPreview('');
    setError('');
    setBroken(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  useEffect(() => {
    if (!file) {
      setPreview('');
      return;
    }
    const url = URL.createObjectURL(file);
    setPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [file]);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  useEffect(() => {
    setBroken(false);
  }, [preview, account?.avatar]);

  if (!open || !account) return null;

  const label = account.display_name || account.username;
  const initial = label.slice(0, 1).toUpperCase();
  const storedAvatar = avatarUrl(account);
  const src = preview || (!broken ? storedAvatar : '');

  const pickFile = (event: ChangeEvent<HTMLInputElement>) => {
    const picked = event.target.files?.[0];
    event.target.value = '';
    if (!picked) return;
    if (!ACCEPTED_TYPES.includes(picked.type)) {
      setError(t('auth_avatar_bad_type', '仅支持 PNG / JPEG / GIF / WebP 图片'));
      return;
    }
    if (picked.size > MAX_AVATAR_BYTES) {
      setError(t('auth_avatar_too_large', '图片不能超过 2 MB'));
      return;
    }
    setError('');
    setFile(picked);
  };

  const save = async () => {
    setError('');
    setBusy(true);
    try {
      if (file) {
        const uploaded = await uploadAvatar(file);
        if (!uploaded.ok) {
          setError(uploaded.error || t('auth_failed', '操作失败'));
          return;
        }
      }
      const trimmed = name.trim();
      if (trimmed !== (account.display_name || '')) {
        const updated = await updateProfile(trimmed);
        if (!updated.ok) {
          setError(updated.error || t('auth_failed', '操作失败'));
          return;
        }
      }
      showToast(t('auth_profile_saved', '已保存'), 'success');
      onClose();
    } finally {
      setBusy(false);
    }
  };

  const clearAvatar = async () => {
    setError('');
    setBusy(true);
    try {
      const removed = await removeAvatar();
      if (!removed.ok) {
        setError(removed.error || t('auth_failed', '操作失败'));
        return;
      }
      setFile(null);
      showToast(t('auth_avatar_removed', '头像已移除'), 'success');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-[200] flex items-center justify-center bg-black/40 p-4">
      <div
        className="animate-menu-pop-down w-full max-w-sm rounded-2xl border border-border bg-surface p-5 shadow-xl"
        role="dialog"
        aria-modal="true"
      >
        <h3 className="text-sm font-semibold">{t('auth_profile_title', '个人设置')}</h3>
        <p className="mt-1 text-[11px] text-muted">
          {t('auth_profile_desc', '修改头像与昵称，只影响你自己的账号。')}
        </p>

        <div className="mt-4 flex items-center gap-4">
          <div className="flex h-16 w-16 shrink-0 items-center justify-center overflow-hidden rounded-2xl bg-accent-soft text-xl font-semibold text-accent-soft-foreground">
            {src ? (
              <img
                src={src}
                alt={label}
                className="h-full w-full object-cover"
                onError={() => setBroken(true)}
              />
            ) : (
              initial
            )}
          </div>
          <div className="flex min-w-0 flex-col gap-1.5">
            <span className="text-xs font-medium">{t('auth_avatar', '头像')}</span>
            <div className="flex flex-wrap items-center gap-1.5">
              <Button size="sm" variant="tertiary" isDisabled={busy} onPress={() => inputRef.current?.click()}>
                {t('auth_avatar_change', '更换头像')}
              </Button>
              {storedAvatar && (
                <span
                  role="button"
                  tabIndex={0}
                  className={`cursor-pointer rounded-lg px-2 py-1 text-xs text-muted transition hover:bg-surface-hover ${
                    busy ? 'pointer-events-none opacity-50' : ''
                  }`}
                  onClick={clearAvatar}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') void clearAvatar();
                  }}
                >
                  {t('auth_avatar_remove', '移除头像')}
                </span>
              )}
            </div>
            <span className="text-[11px] text-muted">
              {t('auth_avatar_hint', '支持 PNG / JPEG / GIF / WebP，最大 2 MB。')}
            </span>
          </div>
          <input
            ref={inputRef}
            type="file"
            accept={ACCEPTED_TYPES.join(',')}
            className="hidden"
            onChange={pickFile}
          />
        </div>

        <div className="mt-4 flex flex-col gap-3">
          <label className="flex flex-col gap-1.5">
            <span className="text-xs font-medium">{t('auth_display_name', '昵称')}</span>
            <input
              className="rounded-lg border border-border bg-field px-3 py-2 text-sm outline-none focus:border-accent"
              value={name}
              maxLength={64}
              placeholder={t('auth_display_name_placeholder', '留空则使用用户名')}
              onChange={(e) => setName(e.target.value)}
            />
            <span className="text-[11px] text-muted">
              {t('auth_display_name_hint', '显示在左下角与账号列表中，不影响登录用户名。')}
            </span>
          </label>

          <div className="rounded-xl border border-border bg-surface-hover/40 px-3 py-2 text-[11px] text-muted">
            <div className="flex items-center justify-between gap-2">
              <span>{t('auth_account_info', '账号信息')}</span>
              <span className="truncate text-foreground">@{account.username}</span>
            </div>
            <div className="mt-1 flex items-center justify-between gap-2">
              <span>{t('auth_role', '角色')}</span>
              <span className="text-foreground">
                {account.role === 'admin'
                  ? t('auth_role_admin', '管理员')
                  : t('auth_role_user', '普通用户')}
              </span>
            </div>
          </div>

          {error && <p className="text-xs text-danger">{error}</p>}
        </div>

        <div className="mt-4 flex justify-end gap-2">
          <Button variant="tertiary" size="sm" isDisabled={busy} onPress={onClose}>
            {t('cancel', '取消')}
          </Button>
          <Button size="sm" isDisabled={busy} onPress={save}>
            {busy ? t('auth_working', '请稍候…') : t('save', '保存')}
          </Button>
        </div>
      </div>
    </div>
  );
}
