import { afterEach, expect, test, vi } from 'vitest'
import { DEFAULT_PREFERENCES, readPreferences, savePreferences } from '../src/renderer/preferences'
import { parseInspectDesktopOptions, parseListDesktopOptions } from '../src/main/desktop-validation'

afterEach(() => { vi.unstubAllGlobals() })

function useStorage() {
  const stored = new Map<string, string>()
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => stored.get(key) ?? null,
    setItem: (key: string, value: string) => stored.set(key, value),
  })
  return stored
}

test('local preferences round-trip only known fields, and desktop bounds reach the main process', () => {
  const stored = useStorage()
  expect(readPreferences().defaultAccess).toBe('confirm')
  const preferences = {
    sendKey: 'ctrl-enter', defaultMode: 'manual', defaultAccess: 'full',
    showRecent: false, startCollapsed: true, maxDepth: 12, maxNodes: 500, timeoutMs: 10000,
  } as const
  const extras = { ...preferences, draft: 'private draft', channel: { id: 'other' } }
  expect(savePreferences(extras)).toBe(true)
  expect(JSON.parse(Array.from(stored.values())[0])).toEqual(preferences)
  const result = readPreferences()
  expect(result).toEqual(preferences)
  expect(parseListDesktopOptions({ timeout_ms: result.timeoutMs })).not.toBeNull()
  expect(parseInspectDesktopOptions({
    target: { hwnd: 42, pid: 3 }, max_depth: result.maxDepth, max_nodes: result.maxNodes, timeout_ms: result.timeoutMs,
  })).not.toBeNull()
})

test('partial, corrupt, and invalid records never opt in to full access', () => {
  const stored = useStorage()
  savePreferences(DEFAULT_PREFERENCES)
  const [key] = stored.keys()
  for (const invalid of [
    '{', 'null', '[]', '{"defaultAccess":"full"}',
    ...[{ sendKey: 'ctrl' }, { defaultMode: 'quick' }, { defaultAccess: true }, { showRecent: 0 },
      { startCollapsed: 'false' }, { maxDepth: 13 }, { maxNodes: 499 }, { timeoutMs: '4000' }]
      .map(value => JSON.stringify({ ...DEFAULT_PREFERENCES, defaultAccess: 'full', ...value })),
  ]) {
    stored.set(key, invalid)
    expect(readPreferences(), invalid).toEqual(DEFAULT_PREFERENCES)
  }
  expect(savePreferences({ ...DEFAULT_PREFERENCES, maxNodes: 0 })).toBe(false)
})

test('unavailable browser storage keeps safe startup defaults and reports unsaved edits', () => {
  const fail = () => { throw new Error('Storage disabled') }
  vi.stubGlobal('localStorage', { getItem: fail, setItem: fail })
  expect(readPreferences()).toEqual(DEFAULT_PREFERENCES)
  expect(savePreferences({ ...DEFAULT_PREFERENCES, defaultAccess: 'full' })).toBe(false)
})
