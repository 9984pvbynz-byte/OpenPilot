import { DESKTOP_LIMITS } from '../shared/desktop-contract';

export type Preferences = {
  sendKey: 'enter' | 'ctrl-enter';
  startCollapsed: boolean;
  showRecent: boolean;
  defaultMode: 'auto' | 'manual';
  defaultAccess: 'confirm' | 'full';
  maxDepth: number;
  maxNodes: number;
  timeoutMs: number;
};

export const DEPTH_OPTIONS = [3, 6, 9, DESKTOP_LIMITS.maxDepth] as const;
export const NODE_OPTIONS = [50, 100, 200, DESKTOP_LIMITS.maxNodes] as const;
export const TIMEOUT_OPTIONS = [2000, DESKTOP_LIMITS.defaultTimeoutMs, 8000, DESKTOP_LIMITS.maxTimeoutMs] as const;

export const DEFAULT_PREFERENCES: Preferences = {
  sendKey: 'enter', startCollapsed: false, showRecent: true,
  defaultMode: 'auto', defaultAccess: 'confirm',
  maxDepth: 6, maxNodes: 200, timeoutMs: DESKTOP_LIMITS.defaultTimeoutMs,
};

const storageKey = 'openpilot.preferences.v1';

// Validate the whole record before honoring a persistent full-access preference.
function parsePreferences(value: unknown): Preferences | null {
  if (!value || typeof value !== 'object') return null;
  const { sendKey, startCollapsed, showRecent, defaultMode, defaultAccess, maxDepth, maxNodes, timeoutMs } =
    value as Partial<Preferences>;
  if ((sendKey !== 'enter' && sendKey !== 'ctrl-enter') ||
      typeof startCollapsed !== 'boolean' || typeof showRecent !== 'boolean' ||
      (defaultMode !== 'auto' && defaultMode !== 'manual') ||
      (defaultAccess !== 'confirm' && defaultAccess !== 'full') ||
      typeof maxDepth !== 'number' || !DEPTH_OPTIONS.some(depth => depth === maxDepth) ||
      typeof maxNodes !== 'number' || !NODE_OPTIONS.some(count => count === maxNodes) ||
      typeof timeoutMs !== 'number' || !TIMEOUT_OPTIONS.some(ms => ms === timeoutMs)) return null;
  return { sendKey, startCollapsed, showRecent, defaultMode, defaultAccess, maxDepth, maxNodes, timeoutMs };
}

export function readPreferences(): Preferences {
  try {
    const raw = localStorage.getItem(storageKey);
    if (raw) {
      const value = parsePreferences(JSON.parse(raw));
      if (value) return value;
    }
  } catch { /* Corrupt or unavailable storage: start with confirmation enabled. */ }
  return { ...DEFAULT_PREFERENCES };
}

export function savePreferences(value: Preferences): boolean {
  const preferences = parsePreferences(value);
  if (!preferences) return false;
  try {
    localStorage.setItem(storageKey, JSON.stringify(preferences));
    return true;
  } catch {
    return false;
  }
}
