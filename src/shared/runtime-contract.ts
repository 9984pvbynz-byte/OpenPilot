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
  changed: 'openpilot:runtime-changed'
} as const

export interface OpenPilotBridge {
  getRuntimeSnapshot(): Promise<RuntimeSnapshot>
  onRuntimeSnapshot(callback: (snapshot: RuntimeSnapshot) => void): () => void
}

declare global {
  interface Window {
    openPilot: OpenPilotBridge
  }
}
