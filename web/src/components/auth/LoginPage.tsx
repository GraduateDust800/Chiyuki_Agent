import { useState, type FormEvent, type ReactNode } from 'react';
import { Button } from '@heroui/react';
import { useAuth } from '../../store/AuthContext';
import { t } from '../../lib/i18n';

type Mode = 'login' | 'register';

export function LoginPage({ setup }: { setup: boolean }): ReactNode {
  const { login, register, status } = useAuth();
  const allowRegister = setup || !!status?.allow_registration;
  const [mode, setMode] = useState<Mode>(setup ? 'register' : 'login');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [code, setCode] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const effectiveMode: Mode = setup ? 'register' : mode;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    if (!username.trim()) {
      setError(t('auth_username_required', '请输入用户名'));
      return;
    }
    if (password.length < 6) {
      setError(t('auth_password_too_short', '密码至少 6 位'));
      return;
    }
    if (effectiveMode === 'register' && password !== confirm) {
      setError(t('auth_password_mismatch', '两次输入的密码不一致'));
      return;
    }
    setBusy(true);
    try {
      const result = effectiveMode === 'register'
        ? await register(username.trim(), password, code.trim())
        : await login(username.trim(), password);
      if (!result.ok) setError(result.error || t('auth_failed', '操作失败'));
    } finally {
      setBusy(false);
    }
  };

  const title = setup
    ? t('auth_setup_title', '创建管理员账号')
    : effectiveMode === 'register'
      ? t('auth_register_title', '注册账号')
      : t('auth_login_title', '登录');

  const subtitle = setup
    ? t('auth_setup_desc', '这是第一次启动，请创建第一个账号；它将成为管理员，并继承现有的会话。')
    : effectiveMode === 'register'
      ? t('auth_register_desc', '注册后即可拥有独立的会话、工作区和历史记录。')
      : t('auth_login_desc', '请输入账号密码以继续。');

  return (
    <div className="flex h-full w-full items-center justify-center overflow-auto bg-background p-4 text-foreground sm:p-6">
      <div className="w-full max-w-sm">
        <div className="mb-6 text-center">
          <div className="mx-auto mb-3 flex h-12 w-12 items-center justify-center rounded-2xl bg-accent-soft text-xl">
            ✨
          </div>
          <h1 className="text-lg font-semibold">{title}</h1>
          <p className="mt-1 text-xs leading-relaxed text-muted">{subtitle}</p>
        </div>

        <form
          onSubmit={submit}
          className="flex flex-col gap-3 rounded-2xl border border-border bg-surface p-5 shadow-sm"
        >
          <label className="flex flex-col gap-1 text-xs text-muted">
            <span>{t('auth_username', '用户名')}</span>
            <input
              autoFocus
              autoComplete="username"
              className="rounded-lg border border-border bg-field px-3 py-2 text-sm text-foreground outline-none focus:border-accent"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              placeholder={t('auth_username_placeholder', '2-32 位字母、数字、_ . -')}
            />
          </label>

          <label className="flex flex-col gap-1 text-xs text-muted">
            <span>{t('auth_password', '密码')}</span>
            <input
              type="password"
              autoComplete={effectiveMode === 'register' ? 'new-password' : 'current-password'}
              className="rounded-lg border border-border bg-field px-3 py-2 text-sm text-foreground outline-none focus:border-accent"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder={t('auth_password_placeholder', '至少 6 位')}
            />
          </label>

          {effectiveMode === 'register' && (
            <label className="flex flex-col gap-1 text-xs text-muted">
              <span>{t('auth_password_confirm', '确认密码')}</span>
              <input
                type="password"
                autoComplete="new-password"
                className="rounded-lg border border-border bg-field px-3 py-2 text-sm text-foreground outline-none focus:border-accent"
                value={confirm}
                onChange={(e) => setConfirm(e.target.value)}
              />
            </label>
          )}

          {effectiveMode === 'register' && status?.registration_locked && (
            <label className="flex flex-col gap-1 text-xs text-muted">
              <span>{t('auth_invite_code', '邀请码')}</span>
              <input
                className="rounded-lg border border-border bg-field px-3 py-2 text-sm text-foreground outline-none focus:border-accent"
                value={code}
                onChange={(e) => setCode(e.target.value)}
              />
            </label>
          )}

          {error && (
            <p className="rounded-lg bg-danger-soft px-3 py-2 text-xs text-danger">{error}</p>
          )}

          <Button type="submit" isDisabled={busy} className="mt-1">
            {busy
              ? t('auth_working', '请稍候…')
              : effectiveMode === 'register'
                ? t('auth_register_btn', '注册并登录')
                : t('auth_login_btn', '登录')}
          </Button>

          {!setup && (
            <div className="flex items-center justify-between text-xs text-muted">
              {allowRegister ? (
                <button
                  type="button"
                  className="text-accent hover:underline"
                  onClick={() => {
                    setMode(effectiveMode === 'login' ? 'register' : 'login');
                    setError('');
                  }}
                >
                  {effectiveMode === 'login'
                    ? t('auth_switch_register', '注册新账号')
                    : t('auth_switch_login', '已有账号，去登录')}
                </button>
              ) : (
                <span>{t('auth_register_closed', '注册已关闭')}</span>
              )}
              <span>{t('auth_cookie_hint', '登录状态会保存在浏览器中')}</span>
            </div>
          )}
        </form>
      </div>
    </div>
  );
}
