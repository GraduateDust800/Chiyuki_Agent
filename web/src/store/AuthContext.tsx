import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';
import {
  changePassword as apiChangePassword,
  fetchStatus,
  login as apiLogin,
  logout as apiLogout,
  register as apiRegister,
  removeMyAvatar,
  setCurrentAccount,
  updateMyProfile,
  uploadMyAvatar,
  type Account,
  type AuthStatus,
} from '../lib/auth';
import { socket } from '../lib/socket';

export type AuthPhase = 'loading' | 'setup' | 'anonymous' | 'authenticated';

type ProfileResult = { ok: boolean; error?: string };

export interface AuthContextValue {
  phase: AuthPhase;
  account: Account | null;
  status: AuthStatus | null;
  isAdmin: boolean;
  login: (username: string, password: string) => Promise<{ ok: boolean; error?: string }>;
  register: (
    username: string,
    password: string,
    code?: string,
  ) => Promise<{ ok: boolean; error?: string }>;
  logout: () => Promise<void>;
  changePassword: (oldPassword: string, newPassword: string) => Promise<{ ok: boolean; error?: string }>;
  updateProfile: (displayName: string) => Promise<ProfileResult>;
  uploadAvatar: (file: File) => Promise<ProfileResult>;
  removeAvatar: () => Promise<ProfileResult>;
  refresh: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

function phaseOf(status: AuthStatus): AuthPhase {
  if (!status.enabled) return 'authenticated';
  if (status.needs_setup) return 'setup';
  return status.authenticated ? 'authenticated' : 'anonymous';
}

export function AuthProvider({ children }: { children: ReactNode }): ReactNode {
  const [status, setStatus] = useState<AuthStatus | null>(null);
  const [phase, setPhase] = useState<AuthPhase>('loading');
  const [account, setAccount] = useState<Account | null>(null);

  const apply = useCallback((next: AuthStatus) => {
    setStatus(next);
    setAccount(next.authenticated ? next.account : null);
    setCurrentAccount(next.authenticated ? next.account : null);
    setPhase(phaseOf(next));
  }, []);

  const refresh = useCallback(async () => {
    try {
      apply(await fetchStatus());
    } catch {
      // The server is down / restarting: keep the previous phase so the app
      // does not flash the login form while the backend reboots.
      setPhase((prev) => (prev === 'loading' ? 'anonymous' : prev));
    }
  }, [apply]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  // A rejected handshake means the cookie expired or the account was disabled:
  // fall back to the login screen instead of silently going dead.
  useEffect(() => {
    const onConnectError = (err: Error & { data?: { code?: string } }) => {
      const message = String(err?.message || '');
      if (message.includes('unauthorized') || err?.data?.code === 'unauthorized') {
        void apiLogout().finally(() => refresh());
      }
    };
    socket.on('connect_error', onConnectError as never);
    return () => {
      socket.off('connect_error', onConnectError as never);
    };
  }, [refresh]);

  const login = useCallback(async (username: string, password: string) => {
    try {
      const result = await apiLogin(username, password);
      if (!result.success) return { ok: false, error: result.error };
      await refresh();
      return { ok: true };
    } catch (err) {
      return { ok: false, error: (err as Error).message };
    }
  }, [refresh]);

  const register = useCallback(async (username: string, password: string, code = '') => {
    try {
      const result = await apiRegister(username, password, code);
      if (!result.success) return { ok: false, error: result.error };
      await refresh();
      return { ok: true };
    } catch (err) {
      return { ok: false, error: (err as Error).message };
    }
  }, [refresh]);

  const logout = useCallback(async () => {
    try {
      socket.disconnect();
    } catch {
      /* ignore */
    }
    await apiLogout();
    await refresh();
  }, [refresh]);

  const changePassword = useCallback(async (oldPassword: string, newPassword: string) => {
    try {
      await apiChangePassword(oldPassword, newPassword);
      return { ok: true };
    } catch (err) {
      return { ok: false, error: (err as Error).message };
    }
  }, []);

  const updateProfile = useCallback(async (displayName: string): Promise<ProfileResult> => {
    try {
      const result = await updateMyProfile({ display_name: displayName });
      setAccount(result.account);
      await refresh();
      return { ok: true };
    } catch (err) {
      return { ok: false, error: (err as Error).message };
    }
  }, [refresh]);

  const uploadAvatar = useCallback(async (file: File): Promise<ProfileResult> => {
    try {
      const result = await uploadMyAvatar(file);
      setAccount(result.account);
      await refresh();
      return { ok: true };
    } catch (err) {
      return { ok: false, error: (err as Error).message };
    }
  }, [refresh]);

  const removeAvatar = useCallback(async (): Promise<ProfileResult> => {
    try {
      const result = await removeMyAvatar();
      setAccount(result.account);
      await refresh();
      return { ok: true };
    } catch (err) {
      return { ok: false, error: (err as Error).message };
    }
  }, [refresh]);

  const value = useMemo<AuthContextValue>(() => ({
    phase,
    account,
    status,
    isAdmin: !!account && (account.role === 'admin' || !!account.legacy),
    login,
    register,
    logout,
    changePassword,
    updateProfile,
    uploadAvatar,
    removeAvatar,
    refresh,
  }), [phase, account, status, login, register, logout, changePassword,
       updateProfile, uploadAvatar, removeAvatar, refresh]);

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used within AuthProvider');
  return ctx;
}
