/**
 * Composable for i18n in Vue components.
 * Provides $t function that uses window.CHIYUKI_I18N translations
 * injected by the server.
 */
const _i18n = (typeof window !== 'undefined' && window.CHIYUKI_I18N) || {};

export function $t(key, fallback) {
    return _i18n[key] || fallback || key;
}

export function useT() {
    return { $t };
}

export default { useT, $t };
