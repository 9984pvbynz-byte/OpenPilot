// Benchmark shell only. No production preload, IPC handlers, or Runtime.
const { app, BrowserWindow } = require('electron')
const { join } = require('node:path')
const { watch } = require('node:fs')

const profile = app.commandLine.getSwitchValue('user-data-dir')
if (!profile) throw new Error('Supply an isolated profile')
app.setPath('userData', profile)
app.setPath('sessionData', profile)

let probe
app.whenReady().then(async () => {
  probe = new BrowserWindow({
    width: 1100, height: 760, useContentSize: true,
    show: false, focusable: false, autoHideMenuBar: true,
    webPreferences: {
      contextIsolation: true, sandbox: true, nodeIntegration: false,
      preload: join(__dirname, 'ready.js'),
    },
  })
  probe.removeMenu()
  // The Windows Electron executable may report EOF on redirected stdin at launch.
  const stop = watch(profile, (_, file) => {
    if (file === 'stop.probe') { stop.close(); app.quit() }
  })
  probe.webContents.on('page-title-updated', (_, title) => {
    if (title === 'OpenPilot:ready') process.stdout.write('READY\n')
  })
  await probe.loadFile(join(__dirname, '../../out/renderer/index.html'))
}).catch(error => {
  console.error(error.message)
  app.exit(1)
})
