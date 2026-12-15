export const MODEL_PROVIDER_IDS = ['openai', 'anthropic', 'gemini', 'openai-compatible', 'ollama'] as const
export type ModelProviderId = typeof MODEL_PROVIDER_IDS[number]
export const MODEL_CAPABILITY_NAMES = ['text_generation', 'tool_calling', 'structured_output', 'vision', 'streaming'] as const
export type ModelCapabilityName = typeof MODEL_CAPABILITY_NAMES[number]
export const MODEL_AGENT_ROLES = ['main', 'planning', 'execution', 'verification'] as const
export type ModelAgentRole = typeof MODEL_AGENT_ROLES[number]

export interface ModelCapabilities {
  text_generation: boolean
  tool_calling: boolean
  structured_output: boolean
  vision: boolean
  streaming: boolean
  source: 'user'
}

export interface ModelChannelConfig {
  provider_id: ModelProviderId
  model_id: string
  display_name: string
  base_url: string
  model_capabilities?: Partial<ModelCapabilities>
  context_window?: number | null
  enabled?: boolean
}
export interface ModelChannel {
  id: string
  provider_id: ModelProviderId
  model_id: string
  display_name: string
  base_url: string
  api_key_reference: string | null
  model_capabilities: ModelCapabilities
  context_window: number | null
  enabled: boolean
  created_at: string
  updated_at: string
}
export interface ModelProvider {
  id: ModelProviderId
  display_name: string
  status: 'planned' | 'implemented_unverified'
  adapter_capabilities: ModelCapabilityName[]
}
export interface ModelRouting {
  default_channel_id: string | null
  roles: Record<ModelAgentRole, string | null>
  task_types: Record<string, string>
}
export interface ModelCredentialStatus { configured: boolean; storage: 'windows-credential-manager' }
export interface ModelChannelIdentity { channel_id: string }
export interface ModelConnectionOptions extends ModelChannelIdentity { timeout_ms?: number }
export type ModelProbe = 'text' | 'json'
export interface ModelChannelTest {
  channel_id: string
  probe?: ModelProbe
  verified: boolean
  adapter_status: 'implemented_unverified'
  model_id: string
  usage?: Record<string, number | null> | null
}
export interface ModelError { code: string; message: string; retry_after_seconds?: number }
export type ModelResult<T> = { request_id: string } & (
  | { status: 'ok'; data: T; error: null }
  | { status: 'error'; data: null; error: ModelError }
)
export type ModelEmptyOptions = Record<string, never>

export interface ModelRequestMap {
  listModelProviders: ModelEmptyOptions
  listModelChannels: ModelEmptyOptions
  createModelChannel: ModelChannelConfig
  updateModelChannel: { channel_id: string; changes: Partial<ModelChannelConfig> }
  deleteModelChannel: ModelChannelIdentity
  testModelChannel: ModelConnectionOptions & { probe?: ModelProbe }
  listChannelModels: ModelConnectionOptions
  getModelRouting: ModelEmptyOptions
  setDefaultModel: { channel_id: string | null }
  assignAgentModel: { role: ModelAgentRole; channel_id: string | null }
  assignTaskModel: { task_type: string; channel_id: string | null }
  setModelCredential: { channel_id: string; api_key: string; expected_base_url?: string; expected_provider_id?: ModelProviderId }
  deleteModelCredential: ModelChannelIdentity
  getModelCredentialStatus: ModelChannelIdentity
}
export interface ModelResponseMap {
  listModelProviders: { providers: ModelProvider[] }
  listModelChannels: { channels: ModelChannel[] }
  createModelChannel: ModelChannel
  updateModelChannel: ModelChannel
  deleteModelChannel: ModelChannelIdentity
  testModelChannel: ModelChannelTest
  listChannelModels: { models: Array<{ id: string; display_name?: string }> }
  getModelRouting: ModelRouting
  setDefaultModel: ModelRouting
  assignAgentModel: ModelRouting
  assignTaskModel: ModelRouting
  setModelCredential: ModelChannelIdentity
  deleteModelCredential: ModelChannelIdentity
  getModelCredentialStatus: ModelCredentialStatus
}
export type ModelMethod = keyof ModelRequestMap
export type ModelBridge = {
  [K in ModelMethod]: (options: ModelRequestMap[K]) => Promise<ModelResult<ModelResponseMap[K]>>
}
export const MODEL_LIMITS = {
  maxRequestBytes: 64 * 1024,
  maxResponseBytes: 1024 * 1024,
  maxApiKeyBytes: 2048,
  minTimeoutMs: 1000,
  maxTimeoutMs: 120000,
  defaultTimeoutMs: 30000,
  httpGraceMs: 1000
} as const
