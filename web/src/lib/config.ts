import type { WebConfig, StreamingLimits } from '../types';

declare global {
  interface Window {
    CHIYUKI_CONFIG?: WebConfig;
    CHIYUKI_I18N?: Record<string, string>;
    CHIYUKI_I18N_FALLBACKS?: Record<string, string>;
    CHIYUKI_LANG?: string;
    chiyukiTheme?: {
      get: () => string;
      resolved: () => string;
      set: (mode: string) => void;
    };
  }
}

export function getConfig(): WebConfig {
  return (typeof window !== 'undefined' && window.CHIYUKI_CONFIG) || {};
}

export function getAvatar(role: 'ai' | 'user') {
  const cfg = getConfig();
  const avatar = cfg.avatar && cfg.avatar[role];
  return avatar || { type: 'text' as const, value: role === 'ai' ? 'AI' : 'U' };
}

/** Read a streaming-limit from config. ``0`` means "no limit". */
export function getStreamingLimit(
  key: keyof StreamingLimits,
  defaultValue: number,
): number {
  const cfg = getConfig();
  const limits = cfg.streaming_limits;
  if (!limits) return defaultValue;
  const val = limits[key];
  if (val === 0) return 0;
  if (typeof val === 'number' && val > 0) return val;
  return defaultValue;
}
