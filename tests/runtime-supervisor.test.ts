import { existsSync } from 'node:fs'
import { copyFile, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { createConnection } from 'node:net'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterEach, expect, test, vi } from 'vitest'
import { RuntimeSupervisor } from '../src/main/runtime-supervisor'
import type { RuntimeSnapshot } from '../src/shared/runtime-contract'

const projectDir = fileURLToPath(new URL('..', import.meta.url))
const onWindows = process.platform === 'win32'
const python = join(projectDir, 'runtime', '.venv', ...(onWindows ? ['Scripts', 'python.exe'] : ['bin', 'python']))
const loopback = '127.0.0.1'
const startupWait = { timeout: 8_000, interval: 25 }
type Endpoint = { pid: number; port: number }

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllEnvs()
})

function pidExists(pid: number): boolean {
  try {
    process.kill(pid, 0)
    return true
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ESRCH') return false
    throw error
  }
}

function portIsOpen(port: number): Promise<boolean> {
  return new Promise((resolve, reject) => {
    const socket = createConnection({ host: loopback, port })
    socket.setTimeout(500)
    socket.once('connect', () => {
      socket.destroy()
      resolve(true)
    })
    socket.once('error', (error: NodeJS.ErrnoException) => {
      if (error.code === 'ECONNREFUSED') resolve(false)
      else reject(error)
    })
    socket.once('timeout', () => socket.destroy(new Error('Runtime TCP probe timed out')))
  })
}

async function confirmGone({ pid, port }: Endpoint): Promise<void> {
  await vi.waitFor(async () => {
    expect(pidExists(pid), `Python PID ${pid}`).toBe(false)
    expect(await portIsOpen(port), `loopback port ${port}`).toBe(false)
  }, { timeout: 3_000, interval: 50 })
}

function watchRuntime(dir: string, onStatus?: (status: RuntimeSnapshot['status']) => void) {
  expect(existsSync(python), 'Install Python Runtime dependencies per README before this process test').toBe(true)
  vi.stubEnv('OPENPILOT_PYTHON', python)
  const statuses: Array<RuntimeSnapshot['status']> = []
  const info = vi.spyOn(console, 'info')
  const supervisor = new RuntimeSupervisor(dir, ({ status }) => {
    statuses.push(status)
    onStatus?.(status)
  })

  async function waitForEndpoint(): Promise<Endpoint> {
    return await vi.waitFor(() => {
      const match = info.mock.calls
        .map(([line]) => /\[runtime\] listening at 127\.0\.0\.1:(\d+) \(PID (\d+)\)/.exec(String(line)))
        .find((line) => line !== null)
      if (!match) throw new Error('Runtime did not announce its endpoint')
      return { port: Number(match[1]), pid: Number(match[2]) }
    }, startupWait)
  }

  return { supervisor, statuses, waitForEndpoint }
}

test('confirms the running Python interpreter and loopback listener are gone before reporting stopped', async () => {
  let endpoint: Endpoint | undefined
  let aliveAtStopped: boolean | undefined
  const { supervisor, statuses, waitForEndpoint } = watchRuntime(projectDir, (status) => {
    if (status === 'stopped' && endpoint) aliveAtStopped = pidExists(endpoint.pid)
  })
  try {
    supervisor.start()
    endpoint = await waitForEndpoint()
    await vi.waitFor(() => expect(supervisor.getSnapshot().status).toBe('connected'), startupWait)
    expect(pidExists(endpoint.pid)).toBe(true)
    expect(await portIsOpen(endpoint.port)).toBe(true)

    const result = await supervisor.stop()

    expect(result).toMatchObject({ status: 'stopped', runtimePid: endpoint.pid, launcherExitCode: 0, runtimeState: 'exited' })
    expect(statuses.slice(-3)).toEqual(['stop-requested', 'stopping', 'stopped'])
    expect(aliveAtStopped).toBe(false)
    expect(await portIsOpen(endpoint.port)).toBe(false)
  } finally {
    await supervisor.stop()
    if (endpoint) await confirmGone(endpoint)
  }
}, 24_000)

test('confirms Python exited when stop is requested before readiness, even if status delivery fails', async () => {
  const { supervisor, statuses } = watchRuntime(projectDir, (status) => {
    if (status === 'stop-requested') throw new Error('Test renderer has closed')
  })
  try {
    supervisor.start()
    const result = await supervisor.stop()

    expect(result).toMatchObject({
      status: 'stopped',
      runtimePid: expect.any(Number),
      launcherPid: expect.any(Number),
      launcherExitCode: 0,
      runtimeState: 'exited'
    })
    expect(statuses).toEqual(['stop-requested', 'stopping', 'stopped'])
    expect(pidExists(result.runtimePid!)).toBe(false)
    expect(pidExists(result.launcherPid!)).toBe(false)
  } finally {
    await supervisor.stop()
  }
}, 15_000)

test.runIf(onWindows)('reports a bounded stop timeout when the launcher exits but its Python worker still listens', async () => {
  const sandbox = await mkdtemp(join(tmpdir(), 'openpilot-stop-test-'))
  const runtimeDir = join(sandbox, 'runtime')
  const release = join(runtimeDir, 'fixture-release')
  const ready = join(runtimeDir, 'fixture-ready.json')
  let subject: ReturnType<typeof watchRuntime> | undefined
  let endpoint: Endpoint | undefined
  try {
    await mkdir(runtimeDir)
    await copyFile(new URL('./fixtures/runtime-stop-timeout.py', import.meta.url), join(runtimeDir, 'openpilot_runtime.py'))
    subject = watchRuntime(sandbox)
    const { supervisor, statuses, waitForEndpoint } = subject
    supervisor.start()
    endpoint = await waitForEndpoint()

    const start = performance.now()
    const result = await supervisor.stop()
    const elapsed = performance.now() - start

    expect(result).toMatchObject({
      status: 'stop-timeout',
      runtimePid: endpoint.pid,
      launcherExitCode: 23,
      launcherExitSignal: null,
      runtimeState: 'running',
      reclaim: { tree: 'not-attempted', treeExitCode: null, launcherSignal: 'not-attempted' }
    })
    expect(result.launcherPid).toEqual(expect.any(Number))
    expect(result.launcherPid).not.toBe(endpoint.pid)
    expect(pidExists(result.launcherPid!)).toBe(false)
    expect(pidExists(endpoint.pid)).toBe(true)
    expect(await portIsOpen(endpoint.port)).toBe(true)
    expect(elapsed).toBeGreaterThanOrEqual(3_900)
    expect(elapsed).toBeLessThan(10_000)
    expect(statuses.slice(-3)).toEqual(['stop-requested', 'stopping', 'stop-timeout'])
    expect(statuses).not.toContain('stopped')
    expect(supervisor.getSnapshot().error).toBeTruthy()
  } finally {
    try {
      if (subject) {
        await writeFile(release, '')
        await subject.supervisor.stop()
        if (!endpoint && existsSync(ready)) endpoint = JSON.parse(await readFile(ready, 'utf8')) as Endpoint
        if (endpoint) await confirmGone(endpoint)
      }
    } finally {
      await rm(sandbox, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 })
    }
  }
}, 26_000)

test.runIf(onWindows)('forces a stuck Runtime to exit without terminating its user application', async () => {
  const sandbox = await mkdtemp(join(tmpdir(), 'openpilot-app-lifetime-'))
  const runtimeDir = join(sandbox, 'runtime')
  const ready = join(runtimeDir, 'fixture-ready.json')
  let subject: ReturnType<typeof watchRuntime> | undefined
  let runtime: Endpoint | undefined
  let application: Endpoint | undefined
  try {
    await mkdir(runtimeDir)
    await copyFile(new URL('./fixtures/runtime-stop-timeout.py', import.meta.url), join(runtimeDir, 'openpilot_runtime.py'))
    await writeFile(join(runtimeDir, 'fixture-stuck'), '')
    subject = watchRuntime(sandbox)
    subject.supervisor.start()
    runtime = await subject.waitForEndpoint()
    application = JSON.parse(await readFile(ready, 'utf8')) as Endpoint
    expect(runtime.pid).not.toBe(application.pid)
    expect(await portIsOpen(application.port)).toBe(true)

    const result = await subject.supervisor.stop()
    expect(result).toMatchObject({
      status: 'stopped', runtimePid: runtime.pid, runtimeState: 'exited',
      reclaim: { tree: 'not-attempted', treeExitCode: null, launcherSignal: 'sent' }
    })
    expect(pidExists(result.launcherPid!)).toBe(false)
    await confirmGone(runtime)
    expect(pidExists(application.pid)).toBe(true)
    expect(await portIsOpen(application.port)).toBe(true)
  } finally {
    try {
      if (subject) {
        await writeFile(join(runtimeDir, 'fixture-release'), '')
        await subject.supervisor.stop()
        if (runtime) await confirmGone(runtime)
        if (!application && existsSync(ready)) application = JSON.parse(await readFile(ready, 'utf8')) as Endpoint
        if (application) await confirmGone(application)
      }
    } finally {
      await rm(sandbox, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 })
    }
  }
}, 26_000)
