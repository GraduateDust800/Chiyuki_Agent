const data: Record<string, string> =
  (typeof window !== 'undefined' && window.CHIYUKI_I18N) || {};
const fallbacks: Record<string, string> =
  (typeof window !== 'undefined' && window.CHIYUKI_I18N_FALLBACKS) || {};

export function t(key: string, fallback?: string): string {
  return data[key] || fallbacks[key] || fallback || key;
}

export function getLang(): string {
  return (typeof window !== 'undefined' && window.CHIYUKI_LANG) || 'en';
}
