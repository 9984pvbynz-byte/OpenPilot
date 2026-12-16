import assert from 'node:assert/strict'
import { mkdir, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { waitForMotion } from './smoke-motion.mjs'

export async function verifyFrontend({ page, evaluate, eventually, root }) {
  const output = join(root, 'out', 'frontend-preview')
  await mkdir(output, { recursive: true })
  const read = (expression) => evaluate(page, expression)
  const wait = (description, expression) => eventually(description, () => read(expression), 15_000)
  const node = (id) => `document.querySelector('[data-testid="${id}"]')`
  const visible = (element) => `!!${element}?.getClientRects().length`
  const click = async (id) => {
    await wait(`${id} available`, `${visible(node(id))} && !${node(id)}.disabled`)
    await read(`${node(id)}.click()`)
  }
  const press = async (key, windowsVirtualKeyCode, modifier) => {
    const event = { key, code: key, windowsVirtualKeyCode, modifiers: modifier === 'Shift' ? 8 : modifier === 'Ctrl' ? 2 : 0 }
    await page.send('Input.dispatchKeyEvent', { ...event, type: key === 'Enter' ? 'keyDown' : 'rawKeyDown', text: key === 'Enter' ? '\r' : '' })
    await page.send('Input.dispatchKeyEvent', { ...event, type: 'keyUp' })
  }
  const type = (text) => page.send('Input.insertText', { text })
  const capture = async (name) => {
    await page.send('Page.bringToFront')
    await waitForMotion(read)
    const { data } = await page.send('Page.captureScreenshot', { format: 'png' })
    await writeFile(join(output, `${name}.png`), Buffer.from(data, 'base64'))
  }
  const hover = async element => {
    await waitForMotion(read)
    const point = await read(`(() => {
      const target = ${element}
      const box = target.getBoundingClientRect()
      const x = box.left + box.width / 2, y = box.top + box.height / 2
      return target.contains(document.elementFromPoint(x, y)) && { x, y }
    })()`)
    assert.ok(point, 'The target is visible and unobstructed')
    await page.send('Input.dispatchMouseEvent', { type: 'mouseMoved', ...point })
    await wait(element + ' hovered', `${element}.matches(':hover')`)
  }

  const input = "document.querySelector('#goal-input')"
  const history = node('history-task')
  const task = node('task-identity')
  const details = node('task-details')
  const sidebar = "document.querySelector('.sidebar')"
  const search = "document.querySelector('#task-search')"
  const taskState = async (status, event) => {
    await wait(`${status} with ${event}`, `${task}?.dataset.status === '${status}' &&
      !!document.querySelector('[data-testid="task-event"][data-event-type="${event}"]')`)
    for (const [name, expected] of Object.entries({
      pause: status === 'CREATED' || status === 'PLANNING',
      resume: status === 'PAUSED', cancel: status !== 'CANCELLED',
    })) {
      assert.equal(await read(visible(node('task-' + name))), expected, `${name} visibility in ${status}`)
    }
  }

  await page.send('Emulation.setFocusEmulationEnabled', { enabled: true })
  await wait('home ready', visible("document.querySelector('#home-title')"))
  assert.equal(await read(`${node('task-create')}.disabled`), true)
  assert.equal(await read(`!${history}`), true, 'Fresh isolated profile has no previous tasks')
  await capture('home')

  await read(`${input}.focus()`)
  await type('  ')
  assert.equal(await read(`${node('task-create')}.disabled`), true, 'Whitespace is not a goal')
  await read(`${input}.select()`)
  const goal = '在记事本中整理会议记录，\n列出本周待办事项。'
  const [first, second] = goal.split('\n')
  await type(first)
  await press('Enter', 13, 'Shift')
  await type(second)
  assert.equal(await read(`${input}.value`), goal, 'Shift+Enter inserts a newline')
  await wait('model setup link ready without channels', `${node('task-model')}?.disabled === false`)
  await press('Tab', 9)
  await wait('keyboard focus on model setup', `${node('task-model')}.matches(':focus-visible')`)
  await press('Enter', 13)
  await wait('no channels: model settings is reachable', `${node('task-model-settings')}?.matches(':focus-visible')`)
  await press('Escape', 27)
  await wait('Escape returns focus to the model picker', `${node('task-model')}.matches(':focus-visible')`)
  await press('Tab', 9)
  await wait('keyboard focus on create', `${node('task-create')}.matches(':focus-visible')`)
  await press('Tab', 9, 'Shift')
  await wait('keyboard focus back on model setup', `${node('task-model')}.matches(':focus-visible')`)
  await press('Tab', 9, 'Shift')
  await wait('keyboard focus back on goal', `${input}.matches(':focus-visible')`)
  await press('Enter', 13)
  await taskState('CREATED', 'task.created')
  const id = await read(`${task}.dataset.taskId`)
  const stored = await read(`window.openPilot.getAgentTask({task_id:${JSON.stringify(id)}})`)
  assert.equal(stored.status, 'ok')
  assert.equal(stored.data.task.goal, goal)
  assert.equal(stored.data.task.status, 'CREATED')
  assert.equal(await read(`${node('saved-goal')}.textContent`), goal)
  assert.equal(await read(`${history}.getAttribute('aria-current')`), 'page')
  assert.equal(await read(`${details}.open`), false, 'Task details start collapsed')
  await capture('workbench')
  await click('task-pause')
  await taskState('PAUSED', 'task.paused')
  await click('task-resume')
  await taskState('PLANNING', 'task.resumed')
  await click('task-cancel')
  await taskState('CANCELLED', 'task.cancelled')
  await read(`${details}.querySelector('summary').click()`)
  await click('task-event-count')
  assert.equal(await read(visible(node('task-event'))), true, 'Task events can be expanded')

  await click('nav-home')
  await wait('new task clears submitted goal', `${input}?.value === ''`)
  const draft = '根据今天的会议记录，帮我起草一份周报。'
  await read(`${input}.focus()`)
  await type(draft)
  await capture('home-with-goal')
  await click('search-open')
  await wait('history search focused', `${search}?.matches(':focus')`)
  await type('不存在的任务')
  await wait('unmatched history filtered', `!${visible(history)}`)
  await read(`${search}.select()`)
  await type('记事本')
  await wait('matching history visible', visible(history))
  await press('Escape', 27)
  await wait('Escape closes search', `!${visible(search)}`)
  await click('history-task')
  await wait('reopen same saved task', `${task}?.dataset.taskId === '${id}' && ${task}.dataset.status === 'CANCELLED'`)
  await click('nav-home')
  await wait('unsent draft preserved', `${input}?.value === ${JSON.stringify(draft)}`)
  await click('task-model')
  await click('task-model-settings')
  await wait('direct link opens model settings', visible(node('model-settings')))
  await click('settings-back')
  await wait('model settings returns to the draft', `${visible(input)} && ${input}.value === ${JSON.stringify(draft)}`)
  await read(`${input}.select()`)
  await press('Backspace', 8)
  await wait('draft cleared', `${input}.value === ''`)

  for (const width of [470, 1000, 1536]) {
    await page.send('Emulation.setDeviceMetricsOverride', {
      width, height: width === 1536 ? 1024 : 900, deviceScaleFactor: 1, mobile: false,
    })
    const narrow = width === 470
    const settled = `innerWidth === ${width} && ${sidebar}.hidden === ${narrow}`
    await wait(`default sidebar state at ${width}px`, settled)
    await capture(`home-${width}`)
    if (narrow) {
      await click('sidebar-open')
      await wait('drawer and task visible', visible(history))
      await hover(history)
      assert.equal(await read(`${sidebar}.getBoundingClientRect().right <= innerWidth && ${sidebar}.scrollWidth <= ${sidebar}.clientWidth`), true)
      await capture('drawer-470')
      await click('sidebar-close')
      await wait('drawer dismissed', settled)
    }

    for (const [target, content] of [
      ['history-task', task], ['nav-desktop', node('desktop-list-submit')],
      ['nav-settings', node('pref-sendKey')], ['nav-home', input],
    ]) {
      if (narrow) await click('sidebar-open')
      await click(target)
      const settings = target === 'nav-settings'
      await wait(`${target} visible at ${width}px`, `${settings ? sidebar + '.hidden' : settled} && ${visible(content)}`)
      assert.equal(await read(`[document.documentElement, document.querySelector('${settings ? '.settings-content' : '#main-content'}')].every(
        element => element.scrollWidth <= element.clientWidth + 1
      )`), true, `${target}: no horizontal overflow at ${width}px`)
      if (settings) {
        await capture('settings-general-' + width)
        await checkShortcutMenu(width)
        if (narrow) await checkTimeoutMenu()
        await click('settings-back')
        await wait('return to desktop tools', `${settled} && ${visible(node('desktop-list-submit'))}`)
      }
    }
  }
  await page.send('Emulation.clearDeviceMetricsOverride')
  await checkPreferences()

  // No screenshots of desktop window titles: run the real UIA query last.
  await click('nav-desktop')
  await click('desktop-list-submit')
  await wait('real windows listed or desktop error', `${visible(node('desktop-window-option'))} || ${visible(node('desktop-error'))}`)
  assert.equal(await read(visible(node('desktop-error'))), false)
  await click('nav-home')
  await wait('desktop list hidden', `!${visible(node('desktop-window-option'))} && ${visible(input)}`)
  console.info('PASS Frontend: keyboard creation, persistent task and lifecycle events, drafts and history search, narrow drawer, four pages at 470/1000/1536px, real desktop list')

  async function checkShortcutMenu(width) {
    const trigger = node('pref-sendKey'), menu = node('pref-sendKey-menu')
    const current = node('pref-sendKey-enter'), alternate = node('pref-sendKey-ctrl-enter')
    await read(`${trigger}.focus()`)
    await press('ArrowDown', 40)
    await wait('selected shortcut focused', `${current}?.ariaChecked === 'true' && ${current}.matches(':focus')`)
    await press('ArrowDown', 40)
    await wait('keyboard focus on Ctrl+Enter', `${alternate}.matches(':focus-visible')`)
    await hover(alternate)
    assert.equal(await read(`(() => {
      const item = ${trigger}.getBoundingClientRect(), box = ${menu}.getBoundingClientRect()
      return Math.abs(box.right - item.right) < 8 &&
        [${menu}, ${trigger}, ${current}, ${alternate}].every(element => {
          const rect = element.getBoundingClientRect()
          return rect.top >= 0 && rect.left >= 0 && rect.bottom <= innerHeight && rect.right <= innerWidth &&
            element.scrollWidth <= element.clientWidth + 1
        })
    })()`), true, 'Shortcut menu aligned and visible at ' + width)
    await capture('settings-send-menu-' + width)
    await press('Escape', 27)
    await wait('Escape closes only the shortcut menu', `${trigger}.ariaExpanded === 'false' && ${trigger}.matches(':focus')`)
  }

  async function checkTimeoutMenu() {
    await page.send('Emulation.setDeviceMetricsOverride', { width: 470, height: 580, deviceScaleFactor: 1, mobile: false })
    await click('settings-desktop')
    const trigger = node('pref-timeoutMs'), menu = node('pref-timeoutMs-menu')
    await wait('minimum window', `innerHeight === 580 && ${visible(trigger)}`)
    await read(`${trigger}.scrollIntoView({block:'center'})`)
    await hover(trigger)
    await click('pref-timeoutMs')
    await wait('timeout default', `${node('pref-timeoutMs-4000')}?.ariaChecked === 'true'`)
    await press('ArrowDown', 40)
    await hover(node('pref-timeoutMs-8000'))
    assert.equal(await read(`(() => {
      const box = ${menu}.getBoundingClientRect(), item = ${trigger}.getBoundingClientRect()
      return box.top >= document.querySelector('.settings-content').getBoundingClientRect().top &&
        box.bottom <= innerHeight && box.right <= innerWidth && Math.abs(item.right - box.right) < 8
    })()`), true, 'Last menu fits inside the scroll area at minimum window size')
    await capture('settings-timeout-menu-470')
    await press('Enter', 13)
    await wait('8s selected', `${trigger}.title === '8 秒'`)
    await page.send('Emulation.setDeviceMetricsOverride', { width: 470, height: 900, deviceScaleFactor: 1, mobile: false })
  }

  async function checkPreferences() {
    await click('nav-settings')
    await click('pref-sendKey')
    await press('ArrowDown', 40)
    await press('Enter', 13)
    await click('pref-showRecent')
    await click('pref-startCollapsed')
    const search = node('settings-search')
    await read(`${search}.focus()`)
    await type('节点')
    await wait('search finds the node limit', `${visible(node('pref-maxNodes'))} && !${visible(node('pref-sendKey'))}`)
    await capture('settings-search')
    await click('pref-maxNodes')
    await click('pref-maxNodes-50')
    await read(`${search}.focus()`)
    await press('Escape', 27)
    await wait('Escape clears search', `${search}?.value === ''`)

    const before = await read('performance.timeOrigin')
    await page.send('Page.reload')
    await wait('reload retains startup preference', `performance.timeOrigin !== ${before} &&
      ${visible(input)} && ${sidebar}.hidden && !${node('task-model')}.disabled`)
    await click('sidebar-open')
    await wait('recents hidden after reload', `${visible(node('nav-settings'))} && !${visible(history)}`)
    await click('nav-settings')
    await click('settings-desktop')
    await click('pref-maxNodes')
    await wait('node limit persisted', `${node('pref-maxNodes-50')}?.ariaChecked === 'true'`)
    await press('Escape', 27)
    await click('settings-general')
    await click('pref-sendKey')
    await wait('shortcut persisted', `${node('pref-sendKey-ctrl-enter')}?.ariaChecked === 'true'`)
    await press('Escape', 27)
    await click('settings-back')
    await read(`${input}.focus()`)
    await type('第一行')
    await press('Enter', 13)
    await type('第二行')
    assert.equal(await read(`${input}.value`), '第一行\n第二行', 'Enter inserts a newline in Ctrl+Enter mode')
    await press('Enter', 13, 'Ctrl')
    await taskState('CREATED', 'task.created')
    assert.equal(await read(`${node('saved-goal')}.textContent`), '第一行\n第二行')
    await click('task-cancel')
    await taskState('CANCELLED', 'task.cancelled')
    const id = await read(`${task}.dataset.taskId`)
    await click('nav-settings')
    await click('settings-reset')
    await wait('reset switches', `${node('pref-startCollapsed')}.ariaChecked === 'false' && ${node('pref-showRecent')}.ariaChecked === 'true'`)
    await click('pref-sendKey')
    await wait('reset shortcut', `${node('pref-sendKey-enter')}?.ariaChecked === 'true'`)
    await press('Escape', 27)
    await click('settings-back')
    await wait('return to the same saved task and restored recents', `${visible(task)} && ${task}.dataset.taskId === '${id}' && ${visible(history)}`)
    console.info('PASS Settings: draft and model link, keyboard/hover at 470/1000/1536px, search, local preferences after reload, Ctrl+Enter submission, reset and return')
  }
}
