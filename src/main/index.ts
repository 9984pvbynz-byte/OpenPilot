import { app, BrowserWindow, ipcMain, type IpcMainInvokeEvent } from 'electron'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
import { IPC } from '../shared/runtime-contract'
import { RuntimeSupervisor } from './runtime-supervisor'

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
    width: 1000,
    height: 730,
    minWidth: 470,
    minHeight: 580,
    backgroundColor: '#edf2f1',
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
