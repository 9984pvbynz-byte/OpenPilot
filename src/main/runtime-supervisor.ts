import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { randomBytes, randomUUID } from 'node:crypto'
import { once } from 'node:events'
import { existsSync } from 'node:fs'
import { isAbsolute, join } from 'node:path'
import { createInterface } from 'node:readline'
import { setTimeout as delay } from 'node:timers/promises'
import type { RuntimeSnapshot } from '../shared/runtime-contract'
import type { ModelChannelIdentity, ModelMethod, ModelResult } from '../shared/model-contract'
import { modelFailure, parseModelRequest } from './model-validation'
import { sendModelRequest } from './model-transport'
import { readModelCredential } from './model-credential-prompt'
import {
  parseDesktopControlOptions, parseDesktopInvokeOptions, parseDesktopSetValueOptions,
  parseInspectDesktopOptions, parseListDesktopOptions
} from './desktop-validation'
import {
  checkHealth, desktopFailure, getDesktopControlCapabilities, inspectDesktopWindow, invokeDesktopControl,
  listDesktopWindows, openRuntimeChannel, parseRuntimeAddress, setDesktopControlValue
} from './runtime-transport'

const START_TIMEOUT = 15_000
const GRACEFUL_STOP_TIMEOUT = 4_000
const RECLAIM_TIMEOUT = 2_000
const VERIFY_STOP_TIMEOUT = 2_000

type RuntimeProcessState = 'not-started' | 'running' | 'exited' | 'unknown'

interface ReclaimResult {
  tree: 'not-attempted' | 'reported-success' | 'failed' | 'timed-out'
  treeExitCode: number | null
  launcherSignal: 'not-attempted' | 'sent' | 'failed'
}

export interface RuntimeStopResult {
  status: 'stopped' | 'stop-timeout' | 'stop-failed'
  launcherPid: number | null
  launcherExitCode: number | null
  launcherExitSignal: NodeJS.Signals | null
  runtimePid: number | null
  runtimeExitCode: number | null
  runtimeState: RuntimeProcessState
  reclaim: ReclaimResult
}

export class RuntimeSupervisor {
  private readonly lifetime = new AbortController()
  private readonly token = randomBytes(32).toString('hex')
  private credentialPrompt?: AbortController
  private child?: ChildProcessWithoutNullStreams
  private runtimePid?: number
  private runtimePort?: number
  private runtimeExited = false
  private termination?: Promise<RuntimeStopResult>
  private stopCompletion?: Promise<RuntimeStopResult>
  private started = false
  private quitting = false
  private snapshot: RuntimeSnapshot = {
    revision: 0,
    status: 'starting',
    health: 'pending',
    message: null,
    error: null
  }

  constructor(
    private readonly projectDir: string,
    private readonly publish: (snapshot: RuntimeSnapshot) => void
  ) {}

  getSnapshot(): RuntimeSnapshot {
    return this.snapshot
  }

  getAgentConnection(): { port: number; token: string; signal: AbortSignal } | null {
    const port = this.connectedPort()
    return port ? { port, token: this.token, signal: this.lifetime.signal } : null
  }

  async listDesktopWindows(value: unknown) {
    const requestId = randomUUID()
    const options = parseListDesktopOptions(value)
    if (!options) return desktopFailure(requestId, 'INVALID_REQUEST', '窗口列表参数不合法。')
    const port = this.connectedPort()
    if (!port) return desktopFailure(requestId, 'RUNTIME_UNAVAILABLE', 'Runtime 尚未连接。')
    return listDesktopWindows(port, this.token, this.lifetime.signal, requestId, options)
  }

  async inspectDesktopWindow(value: unknown) {
    const requestId = randomUUID()
    const options = parseInspectDesktopOptions(value)
    if (!options) return desktopFailure(requestId, 'INVALID_REQUEST', '控件检查参数不合法。')
    const port = this.connectedPort()
    if (!port) return desktopFailure(requestId, 'RUNTIME_UNAVAILABLE', 'Runtime 尚未连接。')
    return inspectDesktopWindow(port, this.token, this.lifetime.signal, requestId, options)
  }

  async getDesktopControlCapabilities(value: unknown) {
    const requestId = randomUUID()
    const options = parseDesktopControlOptions(value)
    if (!options) return desktopFailure(requestId, 'INVALID_REQUEST', '控件能力检测参数不合法。')
    const port = this.connectedPort()
    if (!port) return desktopFailure(requestId, 'RUNTIME_UNAVAILABLE', 'Runtime 尚未连接。')
    return getDesktopControlCapabilities(port, this.token, this.lifetime.signal, requestId, options)
  }

  async invokeDesktopControl(value: unknown) {
    const requestId = randomUUID()
    const options = parseDesktopInvokeOptions(value)
    if (!options) return desktopFailure(requestId, 'INVALID_REQUEST', '控件 Invoke 参数不合法。', false, 'FAILED')
    const port = this.connectedPort()
    if (!port) return desktopFailure(requestId, 'RUNTIME_UNAVAILABLE', 'Runtime 尚未连接。', false, 'FAILED')
    return invokeDesktopControl(port, this.token, this.lifetime.signal, requestId, options)
  }

  async setDesktopControlValue(value: unknown) {
    const requestId = randomUUID()
    const options = parseDesktopSetValueOptions(value)
    if (!options) return desktopFailure(requestId, 'INVALID_REQUEST', '控件 SetValue 参数不合法。', false, 'FAILED')
    const port = this.connectedPort()
    if (!port) return desktopFailure(requestId, 'RUNTIME_UNAVAILABLE', 'Runtime 尚未连接。', false, 'FAILED')
    return setDesktopControlValue(port, this.token, this.lifetime.signal, requestId, options)
  }

  listModelProviders(value: unknown) { return this.modelRequest('listModelProviders', value) }
  listModelChannels(value: unknown) { return this.modelRequest('listModelChannels', value) }
  createModelChannel(value: unknown) { return this.modelRequest('createModelChannel', value) }
  updateModelChannel(value: unknown) { return this.modelRequest('updateModelChannel', value) }
  deleteModelChannel(value: unknown) { return this.modelRequest('deleteModelChannel', value) }
  testModelChannel(value: unknown) { return this.modelRequest('testModelChannel', value) }
  listChannelModels(value: unknown) { return this.modelRequest('listChannelModels', value) }
  getModelRouting(value: unknown) { return this.modelRequest('getModelRouting', value) }
  setDefaultModel(value: unknown) { return this.modelRequest('setDefaultModel', value) }
  assignAgentModel(value: unknown) { return this.modelRequest('assignAgentModel', value) }
  assignTaskModel(value: unknown) { return this.modelRequest('assignTaskModel', value) }
  setModelCredential(_value: unknown) {
    return Promise.resolve(modelFailure(randomUUID(), 'CREDENTIAL_INPUT_REQUIRES_MAIN', '密钥只能通过受控主进程凭证流程设置。'))
  }
  cancelCredentialPrompt(): void {
    this.credentialPrompt?.abort()
  }

  async promptModelCredential(value: unknown, owner: Buffer): Promise<ModelResult<ModelChannelIdentity>> {
    const requestId = randomUUID()
    // Apply the existing exact {channel_id} contract; never trust a renderer-supplied URL or key.
    const options = parseModelRequest('getModelCredentialStatus', value)
    if (!options) return modelFailure(requestId, 'INVALID_REQUEST', '渠道标识不合法。')
    if (this.credentialPrompt) return modelFailure(requestId, 'CREDENTIAL_INPUT_BUSY', '已有密钥输入窗口。')
    this.credentialPrompt = new AbortController()
    const signal = AbortSignal.any([this.lifetime.signal, this.credentialPrompt.signal])
    const cancelled = () => modelFailure(requestId, 'CREDENTIAL_INPUT_CANCELLED', '已取消密钥录入。')
    try {
      const list = await this.listModelChannels({})
      if (list.status === 'error') return list
      if (signal.aborted) return cancelled()
      const channel = list.data.channels.find(({ id }) => id === options.channel_id)
      if (!channel) return modelFailure(requestId, 'CHANNEL_NOT_FOUND', '找不到要设置密钥的渠道。')
      const input = await readModelCredential(this.pythonExecutable(), this.projectDir, owner, channel, signal)
      if (signal.aborted || input.status === 'cancelled') return cancelled()
      if (input.status === 'timeout') return modelFailure(requestId, 'CREDENTIAL_INPUT_TIMEOUT', '密钥输入超时，请重新打开。')
      if (input.status !== 'ok') return modelFailure(requestId, 'CREDENTIAL_INPUT_FAILED', '无法完成 Windows 密钥录入。')
      // Runtime compares the displayed binding under the same lock that protects the write.
      return await this.modelRequest('setModelCredential', {
        channel_id: channel.id, api_key: input.key,
        expected_base_url: channel.base_url, expected_provider_id: channel.provider_id
      })
    } catch {
      // Never propagate a native, process, or transport exception containing credential material.
      return modelFailure(requestId, 'CREDENTIAL_INPUT_FAILED', '无法完成 Windows 密钥录入，请检查凭据状态。')
    } finally {
      this.credentialPrompt = undefined
    }
  }
  deleteModelCredential(value: unknown) { return this.modelRequest('deleteModelCredential', value) }
  getModelCredentialStatus(value: unknown) { return this.modelRequest('getModelCredentialStatus', value) }

  private async modelRequest<K extends ModelMethod>(method: K, value: unknown) {
    const requestId = randomUUID()
    const options = parseModelRequest(method, value)
    if (!options) return modelFailure(requestId, 'INVALID_REQUEST', '模型参数不合法。')
    const port = this.connectedPort()
    if (!port) return modelFailure(requestId, 'RUNTIME_UNAVAILABLE', 'Runtime 尚未连接。')
    return sendModelRequest(port, this.token, this.lifetime.signal, requestId, method, options)
  }

  private connectedPort(): number | undefined {
    if (this.snapshot.status === 'connected' && !this.quitting && !this.lifetime.signal.aborted) return this.runtimePort
  }

  start(): void {
    if (this.started || this.quitting) return
    this.started = true
    const timeout = setTimeout(() => this.fail('Runtime 启动超时。'), START_TIMEOUT)
    void this.launch().catch((error: unknown) => {
      this.fail(error instanceof Error ? error.message : 'Runtime 启动失败。')
    }).finally(() => clearTimeout(timeout))
  }

  stop(): Promise<RuntimeStopResult> {
    this.quitting = true
    this.stopCompletion ??= Promise.resolve().then(() => this.finishStop())
    return this.stopCompletion
  }

  private async finishStop(): Promise<RuntimeStopResult> {
    this.update({ status: 'stop-requested', health: 'unavailable' })
    this.lifetime.abort()
    this.update({ status: 'stopping' })
    const result = await this.terminate()
    this.update({
      status: result.status,
      error: result.status === 'stop-timeout' ? 'Runtime 停止超时，仍有进程未退出。'
        : result.status === 'stop-failed' ? 'Runtime 停止失败，无法确认 Python 进程是否已退出。'
          : this.snapshot.error
    })
    return result
  }

  private pythonExecutable(): string {
    const python = process.env.OPENPILOT_PYTHON || join(
      this.projectDir, 'runtime', '.venv', ...(process.platform === 'win32' ? ['Scripts', 'python.exe'] : ['bin', 'python'])
    )
    if (!isAbsolute(python) || !existsSync(python)) {
      throw new Error('找不到 Python Runtime 环境，请按 README 创建 runtime/.venv。')
    }
    return python
  }

  private async launch(): Promise<void> {
    const runtimeDir = join(this.projectDir, 'runtime')
    const python = this.pythonExecutable()
    const { signal } = this.lifetime
    const child = spawn(python, ['-u', '-m', 'openpilot_runtime'], {
      cwd: runtimeDir,
      stdio: ['pipe', 'pipe', 'pipe'],
      shell: false,
      windowsHide: true,
      env: { ...process.env, PYTHONIOENCODING: 'utf-8' }
    })
    this.child = child
    child.once('error', (error) => this.fail(`无法启动 Python Runtime（${error.name}）。`))
    child.once('exit', (code, exitSignal) => {
      if (!this.quitting) this.fail(`Python Runtime 意外退出（${exitSignal ?? `退出码 ${code}`}）。`)
    })
    child.stdin.on('error', () => this.fail('无法写入 Python Runtime 的启动管道。'))
    const stderr = createInterface({ input: child.stderr, crlfDelay: Infinity })
    stderr.on('line', (line) => console.info(`[runtime:python] ${this.redact(line)}`))

    const stdout = createInterface({ input: child.stdout, crlfDelay: Infinity })
    // Keep reading the private pipe during shutdown: HTTP can be cancelled before the actual PID is known.
    const listening = new Promise<ReturnType<typeof parseRuntimeAddress>>((resolve, reject) => {
      stdout.on('line', (line) => {
        try {
          const report: unknown = JSON.parse(line)
          if (typeof report === 'object' && report !== null && 'type' in report && report.type === 'runtime.process') {
            if (this.runtimePid || !('pid' in report) || typeof report.pid !== 'number' ||
                !Number.isSafeInteger(report.pid) || report.pid < 1) {
              throw new Error('Runtime 返回了无效的进程标识。')
            }
            this.runtimePid = report.pid
            return
          }
          const address = parseRuntimeAddress(line)
          if (this.runtimePid && this.runtimePid !== address.pid) {
            throw new Error('Runtime 进程标识与监听消息不一致。')
          }
          this.runtimePid = address.pid
          resolve(address)
        } catch (error) {
          // JSON.parse errors can contain pieces of the line; don't include bootstrap input in logs.
          reject(error instanceof SyntaxError ? new Error('Runtime 返回了无效的启动消息。') : error)
        }
      })
      stdout.once('close', () => reject(new Error('Python Runtime 在报告监听地址前关闭了启动管道。')))
      stdout.once('error', reject)
    })
    child.stdin.write(`${JSON.stringify({ token: this.token })}\n`)

    let address: ReturnType<typeof parseRuntimeAddress>
    try {
      address = await listening
    } finally {
      stdout.close()
      child.stdout.resume()
    }
    signal.throwIfAborted()
    const { port, pid } = address
    console.info(`[runtime] listening at 127.0.0.1:${port} (PID ${pid})`)
    await checkHealth(port, this.token, signal)
    signal.throwIfAborted()
    this.update({ health: 'ok' })
    const message = await openRuntimeChannel(port, this.token, signal, () => {
      this.fail('Runtime WebSocket 已断开。')
    })
    signal.throwIfAborted()
    this.runtimePort = port
    this.update({ status: 'connected', message })
    console.info('[runtime] health verified; WebSocket ready received')
  }

  private fail(reason: string): void {
    if (this.lifetime.signal.aborted || this.quitting) return
    const error = this.redact(reason)
    console.error(`[runtime] ${error}`)
    this.update({ status: 'failed', health: 'unavailable', error })
    this.lifetime.abort()
    void this.terminate()
  }

  private terminate(): Promise<RuntimeStopResult> {
    this.termination ??= this.finishChild()
    return this.termination
  }

  private async finishChild(): Promise<RuntimeStopResult> {
    const child = this.child
    let reclaim: ReclaimResult = { tree: 'not-attempted', treeExitCode: null, launcherSignal: 'not-attempted' }
    const confirmed = () => {
      const state = this.runtimeProcessState()
      return (state === 'exited' || state === 'not-started') && !isLauncherRunning(child)
    }
    if (child?.pid) {
      console.info('[runtime] closing bootstrap pipe')
      child.stdin.end()
      if (!(await untilConfirmed(confirmed, GRACEFUL_STOP_TIMEOUT))) {
        console.warn('[runtime] graceful shutdown deadline reached; checking owned process tree')
        reclaim = await forceTerminate(child)
        await untilConfirmed(confirmed, VERIFY_STOP_TIMEOUT)
      }
    }

    const runtimeState = this.runtimeProcessState()
    const launcherRunning = isLauncherRunning(child)
    const status = launcherRunning || runtimeState === 'running' ? 'stop-timeout'
      : runtimeState === 'unknown' ? 'stop-failed' : 'stopped'
    const result: RuntimeStopResult = {
      status, runtimeState, reclaim,
      launcherPid: child?.pid ?? null,
      launcherExitCode: child?.exitCode ?? null,
      launcherExitSignal: child?.signalCode ?? null,
      runtimePid: this.runtimePid ?? null,
      runtimeExitCode: this.runtimePid && this.runtimePid === child?.pid ? child.exitCode : null
    }
    // A remaining interpreter can keep pipe handles open; don't let those hold the app open after the deadline.
    child?.stdin.destroy()
    child?.stdout.destroy()
    child?.stderr.destroy()
    child?.unref()
    const log = status === 'stopped' ? console.info : console.error
    log(`[runtime] shutdown result ${JSON.stringify(result)}`)
    return result
  }

  private runtimeProcessState(): RuntimeProcessState {
    if (!this.runtimePid) return this.child?.pid ? 'unknown' : 'not-started'
    if (this.runtimeExited || (this.runtimePid === this.child?.pid && !isLauncherRunning(this.child))) {
      return 'exited'
    }
    try {
      process.kill(this.runtimePid, 0)
      return 'running'
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ESRCH') return 'unknown'
      this.runtimeExited = true
      return 'exited'
    }
  }

  private redact(text: string): string {
    return text.replaceAll(this.token, '[redacted]').slice(0, 1_000)
  }

  private update(changed: Partial<Omit<RuntimeSnapshot, 'revision'>>): void {
    this.snapshot = { ...this.snapshot, ...changed, revision: this.snapshot.revision + 1 }
    try {
      this.publish(this.snapshot)
    } catch {
      // Losing the renderer during shutdown must not interrupt Runtime cleanup.
      console.warn('[runtime] could not publish status to the renderer')
    }
  }
}

function isLauncherRunning(child: ChildProcessWithoutNullStreams | undefined): boolean {
  return !!child?.pid && child.exitCode === null && child.signalCode === null
}

async function forceTerminate(child: ChildProcessWithoutNullStreams): Promise<ReclaimResult> {
  const result: ReclaimResult = { tree: 'not-attempted', treeExitCode: null, launcherSignal: 'not-attempted' }
  // Once our launcher exits, an announced PID is useful for observation, not safe for sending a kill signal.
  if (!isLauncherRunning(child)) return result
  if (process.platform === 'win32') {
    // A Windows venv launcher can own a separate interpreter. Scope escalation to our child tree.
    try {
      const cleanup = spawn(
        join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'taskkill.exe'),
        ['/PID', String(child.pid), '/T', '/F'],
        { stdio: 'ignore', windowsHide: true, shell: false }
      )
      cleanup.on('error', () => {}) // Also handles a late error from killing the helper on timeout.
      const signal = AbortSignal.timeout(RECLAIM_TIMEOUT)
      try {
        const [code] = await once(cleanup, 'exit', { signal })
        result.treeExitCode = code
        result.tree = code === 0 ? 'reported-success' : 'failed'
        if (code === 0) return result
      } catch {
        result.tree = signal.aborted ? 'timed-out' : 'failed'
        cleanup.kill()
      } finally {
        cleanup.unref()
      }
    } catch {
      result.tree = 'failed'
    }
  }
  if (isLauncherRunning(child)) {
    try {
      result.launcherSignal = child.kill('SIGKILL') ? 'sent' : 'failed'
    } catch {
      result.launcherSignal = 'failed'
    }
  }
  return result
}

async function untilConfirmed(confirmed: () => boolean, milliseconds: number): Promise<boolean> {
  const deadline = performance.now() + milliseconds
  while (!confirmed()) {
    const remaining = deadline - performance.now()
    if (remaining <= 0) return false
    await delay(Math.min(remaining, 50))
  }
  return true
}
