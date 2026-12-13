import { createRoot } from 'react-dom/client';
import 'highlight.js/styles/atom-one-dark.css';
import './index.css';
import { AppProvider } from './store/AppContext';
import { AuthProvider, useAuth } from './store/AuthContext';
import { App } from './App';
import { LoginPage } from './components/auth/LoginPage';
import { initThemeBridge, applyTheme, getThemeMode } from './lib/theme';
import { t } from './lib/i18n';

initThemeBridge();
applyTheme(getThemeMode());

/**
 * Gate between "not logged in" and the chat shell.
 *
 * ``AppProvider`` (and therefore the Socket.IO connection) only mounts once an
 * account is authenticated, so an anonymous page never opens a socket that the
 * server would refuse anyway.
 */
function Root() {
  const { phase } = useAuth();

  if (phase === 'loading') {
    return (
      <div className="flex h-full w-full items-center justify-center bg-background text-sm text-muted">
        {t('loading', '加载中…')}
      </div>
    );
  }

  if (phase === 'authenticated') {
    return (
      <AppProvider>
        <App />
      </AppProvider>
    );
  }

  return <LoginPage setup={phase === 'setup'} />;
}

const root = document.getElementById('root');
if (root) {
  createRoot(root).render(
    <AuthProvider>
      <Root />
    </AuthProvider>,
  );
}
