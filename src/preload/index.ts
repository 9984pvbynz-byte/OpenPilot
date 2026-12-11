import { contextBridge, ipcRenderer, type IpcRendererEvent } from 'electron'
import { IPC, type OpenPilotBridge, type RuntimeSnapshot } from '../shared/runtime-contract'

const bridge: OpenPilotBridge = {
  getRuntimeSnapshot: () => ipcRenderer.invoke(IPC.snapshot),
  onRuntimeSnapshot(callback) {
    if (typeof callback !== 'function') throw new TypeError('需要状态回调函数。')
    const listener = (_event: IpcRendererEvent, snapshot: RuntimeSnapshot) => callback(snapshot)
    ipcRenderer.on(IPC.changed, listener)
    return () => { ipcRenderer.removeListener(IPC.changed, listener) }
  },
  listDesktopWindows: (options) => ipcRenderer.invoke(IPC.listDesktopWindows, options),
  inspectDesktopWindow: (options) => ipcRenderer.invoke(IPC.inspectDesktopWindow, options)
}

contextBridge.exposeInMainWorld('openPilot', bridge)
