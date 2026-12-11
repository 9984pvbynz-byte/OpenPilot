import type {
  DesktopInspectData, DesktopInspectOptions, DesktopListData, DesktopListOptions, DesktopResult
} from './desktop-contract'

export const PROTOCOL_VERSION = 1

export interface RuntimeReadyMessage {
  type: 'runtime.ready'
  protocolVersion: typeof PROTOCOL_VERSION
  timestamp: string
}

export interface RuntimeSnapshot {
  revision: number
  status: 'starting' | 'connected' | 'failed' |
    'stop-requested' | 'stopping' | 'stopped' | 'stop-timeout' | 'stop-failed'
  health: 'pending' | 'ok' | 'unavailable'
  message: RuntimeReadyMessage | null
  error: string | null
}

export const IPC = {
  snapshot: 'openpilot:runtime-snapshot',
  changed: 'openpilot:runtime-changed',
  listDesktopWindows: 'openpilot:desktop-windows-list',
  inspectDesktopWindow: 'openpilot:desktop-inspect'
} as const

export interface OpenPilotBridge {
  getRuntimeSnapshot(): Promise<RuntimeSnapshot>
  onRuntimeSnapshot(callback: (snapshot: RuntimeSnapshot) => void): () => void
  listDesktopWindows(options?: DesktopListOptions): Promise<DesktopResult<DesktopListData>>
  inspectDesktopWindow(options: DesktopInspectOptions): Promise<DesktopResult<DesktopInspectData>>
}

declare global {
  interface Window {
    openPilot: OpenPilotBridge
  }
}
