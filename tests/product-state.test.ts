import { expect, test } from 'vitest';
import type { RuntimeSnapshot } from '../src/shared/runtime-contract';
import { runtimeCoreState } from '../src/renderer/product-state';
const snapshot: RuntimeSnapshot = { revision: 1, status: 'connected', health: 'ok', message: { type: 'runtime.ready', protocolVersion: 1, timestamp: '2026-12-11T12:00:00Z' }, error: null };
test('Runtime ready does not imply Agent thinking, execution or completion', () => {
  expect(runtimeCoreState(snapshot)).toBe('IDLE');
});
test.each(['failed', 'stop-failed', 'stop-timeout'] as const)('Runtime %s maps to connection fault presentation', (status) => {
  expect(runtimeCoreState({ ...snapshot, status })).toBe('FAILED');
});
test.each(['starting', 'stop-requested', 'stopping', 'stopped'] as const)('Runtime %s does not fabricate a task stage or pause', (status) => {
  expect(runtimeCoreState({ ...snapshot, status })).toBe('IDLE');
});
