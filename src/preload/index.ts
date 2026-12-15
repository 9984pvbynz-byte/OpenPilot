import { contextBridge, ipcRenderer, type IpcRendererEvent } from 'electron'
import { IPC, type OpenPilotBridge, type RuntimeSnapshot } from '../shared/runtime-contract'
import { AGENT_IPC, type AgentEvent } from '../shared/agent-contract'

const bridge: OpenPilotBridge = {
  createAgentTask: (options) => ipcRenderer.invoke(AGENT_IPC.createAgentTask, options),
  getAgentTask: (options) => ipcRenderer.invoke(AGENT_IPC.getAgentTask, options),
  listAgentTasks: (options) => ipcRenderer.invoke(AGENT_IPC.listAgentTasks, options),
  getAgentTaskEvents: (options) => ipcRenderer.invoke(AGENT_IPC.getAgentTaskEvents, options),
  pauseAgentTask: (options) => ipcRenderer.invoke(AGENT_IPC.pauseAgentTask, options),
  resumeAgentTask: (options) => ipcRenderer.invoke(AGENT_IPC.resumeAgentTask, options),
  cancelAgentTask: (options) => ipcRenderer.invoke(AGENT_IPC.cancelAgentTask, options),
  verifyAgentTask: (options) => ipcRenderer.invoke(AGENT_IPC.verifyAgentTask, options),
  recoverAgentTask: (options) => ipcRenderer.invoke(AGENT_IPC.recoverAgentTask, options),
  prepareAgentStep: (options) => ipcRenderer.invoke(AGENT_IPC.prepareAgentStep, options),
  executeAgentStep: (options) => ipcRenderer.invoke(AGENT_IPC.executeAgentStep, options),
  listAgentAuthorizations: (options) => ipcRenderer.invoke(AGENT_IPC.listAgentAuthorizations, options),
  decideAgentAuthorization: (options) => ipcRenderer.invoke(AGENT_IPC.decideAgentAuthorization, options),
  listAgentTools: (options) => ipcRenderer.invoke(AGENT_IPC.listAgentTools, options),
  subscribeTaskEvents: (options) => ipcRenderer.invoke(AGENT_IPC.subscribeTaskEvents, options),
  unsubscribeTaskEvents: (options) => ipcRenderer.invoke(AGENT_IPC.unsubscribeTaskEvents, options),
  onTaskEvent(callback) {
    if (typeof callback !== 'function') throw new TypeError('需要任务事件回调函数。')
    const listener = (_event: IpcRendererEvent, event: AgentEvent) => callback(event)
    ipcRenderer.on(AGENT_IPC.taskEvent, listener)
    return () => { ipcRenderer.removeListener(AGENT_IPC.taskEvent, listener) }
  },
  getRuntimeSnapshot: () => ipcRenderer.invoke(IPC.snapshot),
  onRuntimeSnapshot(callback) {
    if (typeof callback !== 'function') throw new TypeError('需要状态回调函数。')
    const listener = (_event: IpcRendererEvent, snapshot: RuntimeSnapshot) => callback(snapshot)
    ipcRenderer.on(IPC.changed, listener)
    return () => { ipcRenderer.removeListener(IPC.changed, listener) }
  },
  listDesktopWindows: (options) => ipcRenderer.invoke(IPC.listDesktopWindows, options),
  inspectDesktopWindow: (options) => ipcRenderer.invoke(IPC.inspectDesktopWindow, options),
  getDesktopControlCapabilities: (options) => ipcRenderer.invoke(IPC.getDesktopControlCapabilities, options),
  invokeDesktopControl: (options) => ipcRenderer.invoke(IPC.invokeDesktopControl, options),
  setDesktopControlValue: (options) => ipcRenderer.invoke(IPC.setDesktopControlValue, options),
  listModelProviders: (options) => ipcRenderer.invoke(IPC.listModelProviders, options),
  listModelChannels: (options) => ipcRenderer.invoke(IPC.listModelChannels, options),
  createModelChannel: (options) => ipcRenderer.invoke(IPC.createModelChannel, options),
  updateModelChannel: (options) => ipcRenderer.invoke(IPC.updateModelChannel, options),
  deleteModelChannel: (options) => ipcRenderer.invoke(IPC.deleteModelChannel, options),
  testModelChannel: (options) => ipcRenderer.invoke(IPC.testModelChannel, options),
  listChannelModels: (options) => ipcRenderer.invoke(IPC.listChannelModels, options),
  getModelRouting: (options) => ipcRenderer.invoke(IPC.getModelRouting, options),
  setDefaultModel: (options) => ipcRenderer.invoke(IPC.setDefaultModel, options),
  assignAgentModel: (options) => ipcRenderer.invoke(IPC.assignAgentModel, options),
  assignTaskModel: (options) => ipcRenderer.invoke(IPC.assignTaskModel, options),
  promptModelCredential: (options) => ipcRenderer.invoke(IPC.promptModelCredential, options),
  setModelCredential: (options) => ipcRenderer.invoke(IPC.setModelCredential, options),
  deleteModelCredential: (options) => ipcRenderer.invoke(IPC.deleteModelCredential, options),
  getModelCredentialStatus: (options) => ipcRenderer.invoke(IPC.getModelCredentialStatus, options)
}

contextBridge.exposeInMainWorld('openPilot', bridge)
