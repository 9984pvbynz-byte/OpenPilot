// Run only the offline Electron probe, never the desktop entry point.
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'

assert.equal(process.platform, 'win32', 'This harness targets Windows Electron.')
const bin = resolve(import.meta.dirname, '../../../node_modules/electron/dist/electron.exe')
const profile = mkdtempSync(join(tmpdir(), 'openpilot-offline-'))
try {
  // Don't pass through NODE_OPTIONS, Electron switches, proxies or credentials.
  const env = {}
  for (const key of ['SystemRoot', 'SystemDrive', 'windir', 'ProgramFiles', 'ProgramFiles(x86)', 'ProgramData', 'ComSpec']) {
    if (process.env[key]) env[key] = process.env[key]
  }
  for (const key of ['APPDATA', 'LOCALAPPDATA', 'USERPROFILE', 'TEMP', 'TMP']) env[key] = profile
  const result = spawnSync(bin, [
    join(import.meta.dirname, 'probe.cjs'), `--user-data-dir=${profile}`,
    '--disable-background-networking', '--disable-component-update', '--no-proxy-server',
    '--host-resolver-rules=MAP * ~NOTFOUND', '--noerrdialogs'
  ], { cwd: profile, env, windowsHide: true, encoding: 'utf8', timeout: 25_000 })
  if (result.error) throw result.error
  assert.equal(result.status, 0, result.stdout + result.stderr || 'Electron probe failed.')
  assert.match(result.stdout, /PASS offline isolation/)
  process.stdout.write(result.stdout)
} finally {
  // The directory was allocated by this invocation and cannot be supplied by a caller.
  rmSync(profile, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 })
}
console.log('PASS temporary profile removed')
