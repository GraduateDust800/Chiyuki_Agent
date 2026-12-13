/**
 * WebUI account API client.
 *
 * The server issues an HttpOnly ``chiyuki_auth`` cookie at login, so every
 * request only needs ``credentials: 'same-origin'`` — no token ever touches
 * localStorage. ``currentAccount`` caches the last account we saw so other
 * modules (e.g. the session store) can namespace their localStorage keys per
 * account without threading a prop through the whole tree.
 */

import { t } from './i18n';

export interface Account {
  uid: string | null;
  username: string;
  display_name: string;
  role: 'admin' | 'user' | string;
  avatar?: string;
  avatar_updated_at?: string;
  created_at?: string;
  updated_at?: string;
  last_login?: string;
  disabled?: boolean;
  legacy?: boolean;
}

export interface AuthStatus {
  enabled: boolean;
  needs_setup: boolean;
  allow_registration: boolean;
  registration_locked: boolean;
  authenticated: boolean;
  account: Account | null;
}

export interface AuthResult {
  success: boolean;
  code?: string;
  error?: string;
  account?: Account;
}

let currentAccount: Account | null = null;

export function getCurrentAccount(): Account | null {
  return currentAccount;
}

export function setCurrentAccount(account: Account | null): void {
  currentAccount = account;
}

export function isAdminAccount(account: Account | null = currentAccount): boolean {
  return !!account && (account.role === 'admin' || !!account.legacy);
}

/** localStorage key for the active session, isolated per account. */
export function sessionStoreKey(): string {
  const uid = currentAccount?.uid || 'local';
  return `chiyuki.activeSession.${uid}`;
}

async function parseResponse<T>(response: Response): Promise<T> {
  const text = await response.text();
  let body: unknown = null;
  try {
    body = text ? JSON.parse(text) : null;
  } catch {
    body = null;
  }
  if (!response.ok) {
    const payload = (body || {}) as { code?: string; error?: string; detail?: string };
    const error = new Error(payload.error || payload.detail || payload.code || `HTTP ${response.status}`);
    (error as Error & { code?: string; status?: number }).code = payload.code;
    (error as Error & { status?: number }).status = response.status;
    throw error;
  }
  return body as T;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    ...init,
  });
  return parseResponse<T>(response);
}

export async function fetchStatus(): Promise<AuthStatus> {
  const status = await request<AuthStatus>('/api/auth/status');
  setCurrentAccount(status.authenticated ? status.account : null);
  return status;
}

export async function login(username: string, password: string): Promise<AuthResult> {
  const result = await request<AuthResult>('/api/auth/login', {
    method: 'POST',
    body: JSON.stringify({ username, password }),
  });
  if (result.success && result.account) setCurrentAccount(result.account);
  return result;
}

export async function register(
  username: string,
  password: string,
  code = '',
): Promise<AuthResult> {
  const result = await request<AuthResult>('/api/auth/register', {
    method: 'POST',
    body: JSON.stringify({ username, password, code }),
  });
  if (result.success && result.account) setCurrentAccount(result.account);
  return result;
}

export async function logout(): Promise<void> {
  try {
    await request('/api/auth/logout', { method: 'POST' });
  } catch {
    /* the cookie is cleared server-side even if the response is odd */
  }
  setCurrentAccount(null);
}

export async function changePassword(oldPassword: string, newPassword: string): Promise<void> {
  await request('/api/auth/password', {
    method: 'POST',
    body: JSON.stringify({ old_password: oldPassword, new_password: newPassword }),
  });
}

/** URL of an account's avatar, or ``''`` when it has none. */
export function avatarUrl(account: Account | null | undefined): string {
  if (!account || !account.uid || !account.avatar) return '';
  const version = account.avatar_updated_at ? `?v=${encodeURIComponent(account.avatar_updated_at)}` : '';
  return `/api/avatars/${encodeURIComponent(account.uid)}${version}`;
}

export async function updateMyProfile(payload: { display_name?: string }): Promise<{ account: Account }> {
  const result = await request<{ account: Account }>('/api/auth/me', {
    method: 'PATCH',
    body: JSON.stringify(payload),
  });
  if (result.account) setCurrentAccount(result.account);
  return result;
}

export async function uploadMyAvatar(file: File): Promise<{ account: Account }> {
  const form = new FormData();
  form.append('file', file);
  const response = await fetch('/api/auth/me/avatar', {
    method: 'POST',
    credentials: 'same-origin',
    body: form,
  });
  const result = await parseResponse<{ account: Account }>(response);
  if (result.account) setCurrentAccount(result.account);
  return result;
}

export async function removeMyAvatar(): Promise<{ account: Account }> {
  const result = await request<{ account: Account }>('/api/auth/me/avatar', { method: 'DELETE' });
  if (result.account) setCurrentAccount(result.account);
  return result;
}

export async function listAccounts(): Promise<{ accounts: Account[]; settings: Record<string, unknown> }> {
  return request('/api/auth/accounts');
}

export async function createAccount(payload: {
  username: string;
  password: string;
  role?: string;
  display_name?: string;
}): Promise<{ clients?: never; accounts: Account[] }> {
  return request('/api/auth/accounts', { method: 'POST', body: JSON.stringify(payload) });
}

export async function updateAccount(
  uid: string,
  payload: { role?: string; disabled?: boolean; display_name?: string; password?: string },
): Promise<{ accounts: Account[] }> {
  return request(`/api/auth/accounts/${encodeURIComponent(uid)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  });
}

export async function deleteAccount(uid: string): Promise<{ accounts: Account[] }> {
  return request(`/api/auth/accounts/${encodeURIComponent(uid)}`, { method: 'DELETE' });
}

export async function saveAuthSettings(values: Record<string, unknown>): Promise<{ settings: Record<string, unknown> }> {
  return request('/api/auth/settings', { method: 'POST', body: JSON.stringify(values) });
}

/** Map a server error code to a readable, translated message. */
export function authErrorText(code: string | undefined, fallback?: string): string {
  switch (code) {
    case 'invalid_credentials':
      return t('auth_err_invalid_credentials', '用户名或密码不正确');
    case 'too_many_attempts':
      return t('auth_err_too_many_attempts', '尝试次数过多，请稍后再试');
    case 'registration_closed':
      return t('auth_err_registration_closed', '注册已关闭，请联系管理员');
    case 'invalid_code':
      return t('auth_err_invalid_code', '邀请码不正确');
    case 'auth_disabled':
      return t('auth_err_disabled', '账号系统已关闭');
    case 'unauthorized':
      return t('auth_err_unauthorized', '请先登录');
    case 'forbidden':
      return t('auth_err_forbidden', '需要管理员权限');
    default:
      return fallback || code || t('auth_err_unknown', '操作失败');
  }
}
