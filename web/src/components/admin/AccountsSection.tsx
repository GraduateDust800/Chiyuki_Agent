import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { Button } from '@heroui/react';
import { t } from '../../lib/i18n';
import { confirmDialog } from '../../lib/confirm';
import { showToast } from '../../lib/toast';
import { useAuth } from '../../store/AuthContext';
import {
  createAccount,
  deleteAccount,
  listAccounts,
  saveAuthSettings,
  updateAccount,
  type Account,
} from '../../lib/auth';
import { EmptyState } from './ui';

interface AuthSettings {
  allow_registration?: boolean;
  registration_code?: string;
  cookie_days?: number;
  cookie_secure?: boolean;
}

function formatTime(iso?: string): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso;
  return d.toLocaleString();
}

export function AccountsSection({
  onStatus,
}: {
  onStatus: (msg: string, kind?: string) => void;
}): ReactNode {
  const { account: me } = useAuth();
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [settings, setSettings] = useState<AuthSettings>({});
  const [loading, setLoading] = useState(true);
  const [username, setUsername] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [password, setPassword] = useState('');
  const [role, setRole] = useState('user');
  const [code, setCode] = useState('');
  const [cookieDays, setCookieDays] = useState(30);
  const [allowRegistration, setAllowRegistration] = useState(true);
  const [cookieSecure, setCookieSecure] = useState(false);
  const [busy, setBusy] = useState(false);

  const reload = useCallback(async () => {
    try {
      const data = await listAccounts();
      setAccounts(data.accounts || []);
      const s = (data.settings || {}) as AuthSettings;
      setSettings(s);
      setAllowRegistration(s.allow_registration !== false);
      setCookieDays(Number(s.cookie_days) || 30);
      setCookieSecure(!!s.cookie_secure);
      setCode(String(s.registration_code || ''));
    } catch (err) {
      onStatus((err as Error).message, 'err');
    } finally {
      setLoading(false);
    }
  }, [onStatus]);

  useEffect(() => {
    void reload();
  }, [reload]);

  const create = async () => {
    if (!username.trim() || password.length < 6) {
      onStatus(t('auth_create_invalid', '用户名不能为空，密码至少 6 位'), 'err');
      return;
    }
    setBusy(true);
    try {
      const data = await createAccount({
        username: username.trim(),
        password,
        role,
        display_name: displayName.trim(),
      });
      setAccounts(data.accounts || []);
      setUsername('');
      setDisplayName('');
      setPassword('');
      setRole('user');
      onStatus(t('auth_account_created', '账号已创建'), 'ok');
    } catch (err) {
      onStatus((err as Error).message, 'err');
    } finally {
      setBusy(false);
    }
  };

  const patch = async (uid: string, payload: Parameters<typeof updateAccount>[1]) => {
    try {
      const data = await updateAccount(uid, payload);
      setAccounts(data.accounts || []);
      onStatus(t('auth_account_updated', '已更新'), 'ok');
    } catch (err) {
      onStatus((err as Error).message, 'err');
    }
  };

  const resetPassword = async (target: Account) => {
    const next = window.prompt(
      t('auth_reset_password_prompt', '为该账号设置新密码（至少 6 位）：').replace(
        '{name}',
        target.username,
      ),
    );
    if (!next) return;
    await patch(target.uid || '', { password: next });
  };

  const remove = async (target: Account) => {
    const ok = await confirmDialog({
      title: t('auth_delete_account', '删除账号'),
      description: t(
        'auth_delete_account_confirm',
        '删除「{name}」会连同它的会话、工作区记录一起清除，且无法撤销。',
      ).replace('{name}', target.username),
      confirmLabel: t('settings_memory_delete', '删除'),
      danger: true,
    });
    if (!ok) return;
    try {
      const data = await deleteAccount(target.uid || '');
      setAccounts(data.accounts || []);
      onStatus(t('auth_account_deleted', '账号已删除'), 'ok');
    } catch (err) {
      onStatus((err as Error).message, 'err');
    }
  };

  const saveSettings = async () => {
    try {
      const data = await saveAuthSettings({
        allow_registration: allowRegistration,
        registration_code: code,
        cookie_days: cookieDays,
        cookie_secure: cookieSecure,
      });
      setSettings((data.settings || {}) as AuthSettings);
      onStatus(t('auth_settings_saved', '登录设置已保存'), 'ok');
    } catch (err) {
      onStatus((err as Error).message, 'err');
    }
  };

  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-4 p-3 sm:p-5">
      <section className="rounded-2xl border border-border bg-surface p-4">
        <h3 className="mb-3 text-sm font-semibold">{t('auth_register_settings', '登录与注册')}</h3>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={allowRegistration}
              onChange={(e) => setAllowRegistration(e.target.checked)}
            />
            {t('auth_allow_registration', '允许自助注册')}
          </label>
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={cookieSecure}
              onChange={(e) => setCookieSecure(e.target.checked)}
            />
            {t('auth_cookie_secure', '仅 HTTPS 发送 Cookie')}
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted">
            <span>{t('auth_registration_code', '邀请码（留空则不校验）')}</span>
            <input
              className="rounded-lg border border-border bg-field px-3 py-2 text-sm text-foreground outline-none focus:border-accent"
              value={code}
              onChange={(e) => setCode(e.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted">
            <span>{t('auth_cookie_days', '登录有效期（天）')}</span>
            <input
              type="number"
              min={1}
              max={365}
              className="rounded-lg border border-border bg-field px-3 py-2 text-sm text-foreground outline-none focus:border-accent"
              value={cookieDays}
              onChange={(e) => setCookieDays(Number(e.target.value) || 1)}
            />
          </label>
        </div>
        <div className="mt-3 flex justify-end">
          <Button size="sm" onPress={saveSettings}>
            {t('save', '保存')}
          </Button>
        </div>
      </section>

      <section className="rounded-2xl border border-border bg-surface">
        <div className="flex flex-wrap items-end gap-2 border-b border-separator p-4">
          <label className="flex w-full flex-col gap-1 text-xs text-muted sm:w-auto">
            <span>{t('auth_username', '用户名')}</span>
            <input
              className="w-full rounded-lg border border-border bg-field px-3 py-2 text-sm text-foreground outline-none focus:border-accent sm:w-40"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted">
            <span>{t('auth_display_name', '显示名')}</span>
            <input
              className="w-full rounded-lg border border-border bg-field px-3 py-2 text-sm text-foreground outline-none focus:border-accent sm:w-40"
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted">
            <span>{t('auth_password', '密码')}</span>
            <input
              type="password"
              className="w-full rounded-lg border border-border bg-field px-3 py-2 text-sm text-foreground outline-none focus:border-accent sm:w-40"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted">
            <span>{t('auth_role', '角色')}</span>
            <select
              className="rounded-lg border border-border bg-field px-3 py-2 text-sm text-foreground outline-none focus:border-accent"
              value={role}
              onChange={(e) => setRole(e.target.value)}
            >
              <option value="user">{t('auth_role_user', '普通用户')}</option>
              <option value="admin">{t('auth_role_admin', '管理员')}</option>
            </select>
          </label>
          <Button size="sm" isDisabled={busy} onPress={create}>
            {t('auth_create_account', '创建账号')}
          </Button>
        </div>

        {loading ? (
          <EmptyState text={t('loading', '加载中…')} />
        ) : accounts.length === 0 ? (
          <EmptyState text={t('auth_no_accounts', '暂无账号')} />
        ) : (
          <div className="admin-table-scroll overflow-x-auto">
            <div className="min-w-[760px] divide-y divide-separator">
            <div className="grid grid-cols-[1fr_120px_90px_170px_220px] gap-2 px-4 py-2 text-[11px] font-semibold uppercase tracking-wide text-muted">
              <span>{t('auth_username', '用户名')}</span>
              <span>{t('auth_role', '角色')}</span>
              <span>{t('auth_status', '状态')}</span>
              <span>{t('auth_last_login', '最近登录')}</span>
              <span className="text-right">{t('admin_col_actions', '操作')}</span>
            </div>
            {accounts.map((item) => {
              const isSelf = !!me && me.uid === item.uid;
              return (
                <div
                  key={item.uid || item.username}
                  className="grid grid-cols-[1fr_120px_90px_170px_220px] items-center gap-2 px-4 py-2 text-sm"
                >
                  <div className="min-w-0">
                    <div className="truncate">{item.display_name || item.username}</div>
                    <div className="truncate text-[11px] text-muted">@{item.username}</div>
                  </div>
                  <span className="text-xs">
                    {item.role === 'admin'
                      ? t('auth_role_admin', '管理员')
                      : t('auth_role_user', '普通用户')}
                  </span>
                  <span className={`text-xs ${item.disabled ? 'text-danger' : 'text-muted'}`}>
                    {item.disabled ? t('auth_disabled', '已禁用') : t('auth_active', '正常')}
                  </span>
                  <span className="truncate text-xs text-muted">{formatTime(item.last_login)}</span>
                  <div className="flex justify-end gap-1">
                    <Button size="sm" variant="secondary" onPress={() => resetPassword(item)}>
                      {t('auth_reset_password', '重置密码')}
                    </Button>
                    {!isSelf && (
                      <Button
                        size="sm"
                        variant="tertiary"
                        onPress={() => patch(item.uid || '', { disabled: !item.disabled })}
                      >
                        {item.disabled ? t('auth_enable', '启用') : t('auth_disable', '禁用')}
                      </Button>
                    )}
                    {!isSelf && (
                      <Button size="sm" variant="danger-soft" onPress={() => remove(item)}>
                        {t('settings_memory_delete', '删除')}
                      </Button>
                    )}
                  </div>
                </div>
              );
            })}
            </div>
          </div>
        )}
      </section>

      <p className="text-xs text-muted">
        {t(
          'auth_isolation_hint',
          '账号之间只会隔离会话列表、对话历史、工作区与附件下载；模型工具仍以主程序用户身份运行，不要把这里当成多租户安全边界。',
        )}
      </p>
    </div>
  );
}
