import assert from 'node:assert/strict'
import { mkdir, writeFile } from 'node:fs/promises'
import { join } from 'node:path'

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
  const press = async (key, windowsVirtualKeyCode, shift = false) => {
    const event = { key, code: key, windowsVirtualKeyCode, modifiers: shift ? 8 : 0 }
    await page.send('Input.dispatchKeyEvent', { ...event, type: key === 'Enter' ? 'keyDown' : 'rawKeyDown', text: key === 'Enter' ? '\r' : '' })
    await page.send('Input.dispatchKeyEvent', { ...event, type: 'keyUp' })
  }
  const type = (text) => page.send('Input.insertText', { text })
  const capture = async (name) => {
    await read('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))')
    const { data } = await page.send('Page.captureScreenshot', { format: 'png' })
    await writeFile(join(output, `${name}.png`), Buffer.from(data, 'base64'))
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
  await press('Enter', 13, true)
  await type(second)
  assert.equal(await read(`${input}.value`), goal, 'Shift+Enter inserts a newline')
  await press('Tab', 9)
  await wait('keyboard focus on create', `${node('task-create')}.matches(':focus-visible')`)
  await press('Tab', 9, true)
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
      const point = await read(`(() => {
        const box = ${history}.getBoundingClientRect()
        return { x: box.left + box.width / 2, y: box.top + box.height / 2 }
      })()`)
      await page.send('Input.dispatchMouseEvent', { type: 'mouseMoved', ...point })
      await wait('history hovered inside narrow drawer', `${history}.matches(':hover')`)
      assert.equal(await read(`${sidebar}.getBoundingClientRect().right <= innerWidth && ${sidebar}.scrollWidth <= ${sidebar}.clientWidth`), true)
      await capture('drawer-470')
      await click('sidebar-close')
      await wait('drawer dismissed', settled)
    }

    for (const [target, content] of [
      ['history-task', task], ['nav-desktop', node('desktop-list-submit')],
      ['nav-settings', node('model-settings')], ['nav-home', input],
    ]) {
      if (narrow) await click('sidebar-open')
      await click(target)
      await wait(`${target} visible at ${width}px`, `${settled} && ${visible(content)}`)
      assert.equal(await read(`[document.documentElement, document.querySelector('#main-content')].every(
        element => element.scrollWidth <= element.clientWidth + 1
      )`), true, `${target}: no horizontal overflow at ${width}px`)
    }
  }
  await page.send('Emulation.clearDeviceMetricsOverride')

  // No screenshots of desktop window titles: run the real UIA query last.
  await click('nav-desktop')
  await click('desktop-list-submit')
  await wait('real windows listed or desktop error', `${visible(node('desktop-window-option'))} || ${visible(node('desktop-error'))}`)
  assert.equal(await read(visible(node('desktop-error'))), false)
  await click('nav-home')
  await wait('desktop list hidden', `!${visible(node('desktop-window-option'))} && ${visible(input)}`)
  console.info('PASS Frontend: keyboard creation, persistent task and lifecycle events, drafts and history search, narrow drawer, four pages at 470/1000/1536px, real desktop list')
}
