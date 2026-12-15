import type {
  DesktopActionData, DesktopCapabilitiesData, DesktopControlOptions, DesktopInspectData, DesktopInspectOptions,
  DesktopInvokeOptions, DesktopListData, DesktopListOptions, DesktopResult, DesktopSetValueOptions
} from './desktop-contract'
import type { ModelBridge, ModelChannelIdentity, ModelResult } from './model-contract'
import type { AgentBridge } from './agent-contract'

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
  inspectDesktopWindow: 'openpilot:desktop-inspect',
  getDesktopControlCapabilities: 'openpilot:desktop-control-capabilities',
  invokeDesktopControl: 'openpilot:desktop-control-invoke',
  setDesktopControlValue: 'openpilot:desktop-control-set-value',
  listModelProviders: 'openpilot:model-providers-list',
  listModelChannels: 'openpilot:model-channels-list',
  createModelChannel: 'openpilot:model-channels-create',
  updateModelChannel: 'openpilot:model-channels-update',
  deleteModelChannel: 'openpilot:model-channels-delete',
  testModelChannel: 'openpilot:model-channels-test',
  listChannelModels: 'openpilot:model-models-list',
  getModelRouting: 'openpilot:model-routing-get',
  setDefaultModel: 'openpilot:model-routing-default',
  assignAgentModel: 'openpilot:model-routing-role',
  assignTaskModel: 'openpilot:model-routing-task',
  promptModelCredential: 'openpilot:model-credentials-prompt',
  setModelCredential: 'openpilot:model-credentials-set',
  deleteModelCredential: 'openpilot:model-credentials-delete',
  getModelCredentialStatus: 'openpilot:model-credentials-status'
} as const

export interface OpenPilotBridge extends ModelBridge, AgentBridge {
  promptModelCredential(options: ModelChannelIdentity): Promise<ModelResult<ModelChannelIdentity>>
  getRuntimeSnapshot(): Promise<RuntimeSnapshot>
  onRuntimeSnapshot(callback: (snapshot: RuntimeSnapshot) => void): () => void
  listDesktopWindows(options?: DesktopListOptions): Promise<DesktopResult<DesktopListData>>
  inspectDesktopWindow(options: DesktopInspectOptions): Promise<DesktopResult<DesktopInspectData>>
  getDesktopControlCapabilities(options: DesktopControlOptions): Promise<DesktopResult<DesktopCapabilitiesData>>
  invokeDesktopControl(options: DesktopInvokeOptions): Promise<DesktopResult<DesktopActionData>>
  setDesktopControlValue(options: DesktopSetValueOptions): Promise<DesktopResult<DesktopActionData>>
}

declare global {
  interface Window {
    openPilot: OpenPilotBridge
  }
}
