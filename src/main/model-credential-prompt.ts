import { spawn } from 'node:child_process'
import { join } from 'node:path'
import { MODEL_LIMITS, type ModelChannel } from '../shared/model-contract'

type NativeInput = { status: 'ok'; key: string } | { status: 'failed' | 'cancelled' | 'timeout' }

/** Private, one-shot binary stdout. Nothing from either output stream is logged or sent to IPC. */
export async function readModelCredential(python: string, projectDir: string, owner: Buffer,
  channel: Pick<ModelChannel, 'base_url' | 'provider_id'>, signal: AbortSignal): Promise<NativeInput> {
  if (signal.aborted) return { status: 'cancelled' }
  if (process.platform !== 'win32') return { status: 'failed' }
  const hwnd = owner.length === 8 ? owner.readBigUInt64LE() : owner.readUInt32LE()
  const script = join(projectDir, 'runtime', 'model_credential_prompt.py')
  return new Promise<NativeInput>((resolve) => {
    const child = spawn(python, ['-I', '-S', '-u', script], {
      shell: false, windowsHide: true, stdio: ['pipe', 'pipe', 'ignore']
    })
    const bytes = Buffer.alloc(MODEL_LIMITS.maxApiKeyBytes)
    let length = 0
    let stopping: NativeInput | undefined
    let cleanup: NodeJS.Timeout | undefined
    const abort = () => stop({ status: 'cancelled' })
    const deadline = setTimeout(() => stop({ status: 'timeout' }), 180_000)
    function finish(result: NativeInput): void {
      signal.removeEventListener('abort', abort)
      clearTimeout(deadline)
      clearTimeout(cleanup)
      bytes.fill(0)
      resolve(result)
    }
    function stop(result: NativeInput): void {
      if (stopping) return
      stopping = result
      // EOF is observed by the interpreter, including when a Windows venv launcher is in between.
      child.stdin.destroy()
      cleanup = setTimeout(() => {
        child.stdout.destroy()
        if (child.exitCode === null && !child.signalCode) child.kill()
        child.unref()
        finish(result)
      }, 1_500)
    }
    signal.addEventListener('abort', abort, { once: true })
    child.once('error', () => stop({ status: 'failed' }))
    child.stdin.on('error', () => stop({ status: 'failed' }))
    child.stdout.on('error', () => stop({ status: 'failed' }))
    child.stdout.on('data', (chunk: Buffer) => {
      if (length + chunk.length > bytes.length || chunk.some(byte => byte < 0x21 || byte > 0x7e)) {
        stop({ status: 'failed' })
      } else if (!stopping) {
        length += chunk.copy(bytes, length)
      }
      chunk.fill(0)
    })
    child.once('close', (code) => {
      if (stopping) return finish(stopping)
      if (code === 2 && length === 0) return finish({ status: 'cancelled' })
      if (code !== 0 || !length) return finish({ status: 'failed' })
      finish({ status: 'ok', key: bytes.toString('ascii', 0, length) })
    })
    // Keep stdin open as a lifeline. The script accepts exactly one endpoint, never a command.
    child.stdin.write(JSON.stringify({
      owner: hwnd.toString(), base_url: channel.base_url, provider_id: channel.provider_id
    }) + '\n')
  })
}
