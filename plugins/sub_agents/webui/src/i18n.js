/**
 * Simple i18n utility for Sub-Agents WebUI.
 * Uses translations injected by the server via window.CHIYUKI_I18N.
 */
const _i18n = (typeof window !== 'undefined' && window.CHIYUKI_I18N) || {};

export function $t(key, fallback) {
    return _i18n[key] || fallback || key;
}

export default { $t };
