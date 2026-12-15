import { app, BrowserWindow, ipcMain, type IpcMainInvokeEvent } from 'electron'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
import { IPC } from '../shared/runtime-contract'
import { RuntimeSupervisor } from './runtime-supervisor'
import { AgentClient } from './agent-client'
import { AGENT_IPC, AGENT_ROUTES, type AgentMethod } from '../shared/agent-contract'

let runtime: RuntimeSupervisor | undefined
let shutdown: Promise<void> | undefined
let finishedShutdown = false
let startupFailed = false

function trustedDevelopmentUrl(): string | undefined {
  if (app.isPackaged || !process.env.ELECTRON_RENDERER_URL) return undefined
  const url = new URL(process.env.ELECTRON_RENDERER_URL)
  if (url.protocol !== 'http:' || url.hostname !== '127.0.0.1' ||
      url.username || url.password || url.pathname !== '/' || url.search || url.hash) {
    throw new Error('The development renderer must use an HTTP loopback URL.')
  }
  return url.href
}

async function boot(): Promise<void> {
  const html = join(__dirname, '../renderer/index.html')
  const devUrl = trustedDevelopmentUrl()
  const rendererUrl = devUrl ?? pathToFileURL(html).href

  const desktop = new BrowserWindow({
    title: 'OpenPilot',
    width: 1360,
    height: 900,
    minWidth: 470,
    minHeight: 580,
    backgroundColor: '#ffffff',
    autoHideMenuBar: true,
    webPreferences: {
      preload: join(__dirname, '../preload/index.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true
    }
  })
  const contents = desktop.webContents
  contents.setWindowOpenHandler(() => ({ action: 'deny' }))
  contents.on('will-navigate', (event) => event.preventDefault())
  contents.on('will-redirect', (event) => event.preventDefault())
  contents.on('will-attach-webview', (event) => event.preventDefault())
  contents.session.setPermissionCheckHandler(() => false)
  contents.session.setPermissionRequestHandler((_requester, _permission, callback) => callback(false))

  const supervisor = new RuntimeSupervisor(app.getAppPath(), (snapshot) => {
    if (!contents.isDestroyed() && contents.getURL() === rendererUrl) contents.send(IPC.changed, snapshot)
  })
  runtime = supervisor
  function assertTrustedRenderer(event: IpcMainInvokeEvent): void {
    if (contents.isDestroyed() || event.sender !== contents ||
        event.senderFrame !== contents.mainFrame || event.senderFrame?.url !== rendererUrl) {
      throw new Error('Untrusted renderer request.')
    }
  }
  const agent = new AgentClient(() => supervisor.getAgentConnection(), (event) => {
    if (!contents.isDestroyed() && contents.getURL() === rendererUrl) contents.send(AGENT_IPC.taskEvent, event)
  })
  contents.once('destroyed', () => agent.close())
  for (const method of Object.keys(AGENT_ROUTES) as AgentMethod[]) {
    ipcMain.handle(AGENT_IPC[method], (event, value: unknown) => {
      assertTrustedRenderer(event)
      return agent.call(method, value)
    })
  }
  ipcMain.handle(AGENT_IPC.subscribeTaskEvents, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return agent.subscribe(value)
  })
  ipcMain.handle(AGENT_IPC.unsubscribeTaskEvents, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return agent.unsubscribe(value)
  })
  ipcMain.handle(IPC.snapshot, (event) => {
    assertTrustedRenderer(event)
    return supervisor.getSnapshot()
  })
  ipcMain.handle(IPC.listDesktopWindows, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return supervisor.listDesktopWindows(value)
  })
  ipcMain.handle(IPC.inspectDesktopWindow, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return supervisor.inspectDesktopWindow(value)
  })
  ipcMain.handle(IPC.getDesktopControlCapabilities, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return supervisor.getDesktopControlCapabilities(value)
  })
  ipcMain.handle(IPC.invokeDesktopControl, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return supervisor.invokeDesktopControl(value)
  })
  ipcMain.handle(IPC.setDesktopControlValue, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return supervisor.setDesktopControlValue(value)
  })
  ipcMain.handle(IPC.listModelProviders, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return supervisor.listModelProviders(value)
  })
  ipcMain.handle(IPC.listModelChannels, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return supervisor.listModelChannels(value)
  })
  ipcMain.handle(IPC.createModelChannel, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return supervisor.createModelChannel(value)
  })
  ipcMain.handle(IPC.updateModelChannel, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return supervisor.updateModelChannel(value)
  })
  ipcMain.handle(IPC.deleteModelChannel, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return supervisor.deleteModelChannel(value)
  })
  ipcMain.handle(IPC.testModelChannel, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return supervisor.testModelChannel(value)
  })
  ipcMain.handle(IPC.listChannelModels, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return supervisor.listChannelModels(value)
  })
  ipcMain.handle(IPC.getModelRouting, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return supervisor.getModelRouting(value)
  })
  ipcMain.handle(IPC.setDefaultModel, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return supervisor.setDefaultModel(value)
  })
  ipcMain.handle(IPC.assignAgentModel, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return supervisor.assignAgentModel(value)
  })
  ipcMain.handle(IPC.assignTaskModel, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return supervisor.assignTaskModel(value)
  })
  ipcMain.handle(IPC.promptModelCredential, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return supervisor.promptModelCredential(value, desktop.getNativeWindowHandle())
  })
  contents.once('destroyed', () => supervisor.cancelCredentialPrompt())
  contents.on('render-process-gone', () => supervisor.cancelCredentialPrompt())
  contents.on('did-start-navigation', ({ isMainFrame }) => {
    if (isMainFrame) supervisor.cancelCredentialPrompt()
  })
  ipcMain.handle(IPC.setModelCredential, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return supervisor.setModelCredential(value)
  })
  ipcMain.handle(IPC.deleteModelCredential, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return supervisor.deleteModelCredential(value)
  })
  ipcMain.handle(IPC.getModelCredentialStatus, (event, value: unknown) => {
    assertTrustedRenderer(event)
    return supervisor.getModelCredentialStatus(value)
  })

  let windowClosing = false
  desktop.once('close', () => { windowClosing = true })
  supervisor.start()
  try {
    if (devUrl) await desktop.loadURL(devUrl)
    else await desktop.loadFile(html)
  } catch (error) {
    // Closing the window while it loads is an intentional cancellation.
    if (!windowClosing) throw error
  }
}

function stopRuntime(): Promise<void> {
  shutdown ??= (async () => {
    try {
      await runtime?.stop()
    } catch {
      console.error('[runtime] unexpected shutdown error')
    }
  })()
  return shutdown
}

app.on('window-all-closed', () => app.quit())
app.on('before-quit', (event) => {
  if (startupFailed) {
    // app.exit() below owns this path; another quit must not bypass cleanup.
    event.preventDefault()
    return
  }
  if (!runtime || finishedShutdown) return
  event.preventDefault()
  if (shutdown) return
  void stopRuntime().then(() => {
    finishedShutdown = true
    if (!startupFailed) app.quit()
  })
})

void app.whenReady().then(boot).catch(async (error: unknown) => {
  startupFailed = true
  console.error('[desktop] could not initialize window', error)
  await stopRuntime()
  // app.quit() drives Electron's normal shutdown and does not pass through process.exitCode.
  app.exit(1)
})
