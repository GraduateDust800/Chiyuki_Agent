const THEME_KEY = 'chiyuki.theme';

export type ThemeMode = 'system' | 'light' | 'dark';

export function getThemeMode(): ThemeMode {
  try {
    const v = localStorage.getItem(THEME_KEY);
    return v === 'light' || v === 'dark' ? v : 'system';
  } catch {
    return 'system';
  }
}

export function resolveTheme(mode: ThemeMode): 'light' | 'dark' {
  if (mode === 'system') {
    return window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  }
  return mode;
}

let themeAnimTimer: number | undefined;

// Keeps the mobile browser chrome (address bar / status bar) in step with the
// app background, so switching themes does not leave a mismatched strip.
const THEME_COLORS: Record<'light' | 'dark', string> = {
  light: '#f7f7f9',
  dark: '#15171f',
};

function applyResolved(resolved: 'light' | 'dark') {
  const root = document.documentElement;
  root.setAttribute('data-theme', resolved);
  root.classList.toggle('dark', resolved === 'dark');
  root.classList.toggle('light', resolved === 'light');
  document
    .querySelector('meta[name="theme-color"]')
    ?.setAttribute('content', THEME_COLORS[resolved]);
}

export function applyTheme(mode: ThemeMode) {
  const resolved = resolveTheme(mode);
  const root = document.documentElement;
  // Only cross-fade when the resolved theme actually changes, and never on the
  // very first paint (no data-theme yet) where it would animate the whole app in.
  if (root.dataset.theme && root.dataset.theme !== resolved) {
    root.classList.add('theme-anim');
    window.clearTimeout(themeAnimTimer);
    themeAnimTimer = window.setTimeout(() => root.classList.remove('theme-anim'), 420);
  }
  applyResolved(resolved);
  window.dispatchEvent(
    new CustomEvent('chiyuki:themechange', { detail: { mode, theme: resolved } }),
  );
}

export function setThemeMode(mode: ThemeMode) {
  try {
    localStorage.setItem(THEME_KEY, mode);
  } catch {
    /* ignore */
  }
  applyTheme(mode);
}

export function initThemeBridge() {
  window.chiyukiTheme = {
    get: () => getThemeMode(),
    resolved: () => resolveTheme(getThemeMode()),
    set: (mode: string) => setThemeMode(mode as ThemeMode),
  };
}
