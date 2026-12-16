import assert from 'node:assert/strict'
import { once } from 'node:events'
import { writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { join } from 'node:path'
import { waitForMotion } from './smoke-motion.mjs'

// Only the isolated smoke profile talks to this unauthenticated loopback fixture.
// No model service, credential or desktop task is needed.
async function modelFixture() {
  const calls = []
  const jsonReplies = ['{"ok":1}', '{"ok":true}']
  const server = createServer(async (request, response) => {
    response.setHeader('Content-Type', 'application/json')
    if (request.headers.authorization) {
      calls.push('unexpected authorization')
      response.writeHead(403).end('{}')
      return
    }
    if (request.method === 'GET' && request.url === '/v1/models') {
      calls.push('list')
      response.end(JSON.stringify({ object: 'list', data: [{ id: 'demo-alpha' }, { id: 'demo-beta' }] }))
      return
    }
    if (request.method === 'POST' && request.url === '/v1/chat/completions') {
      let body = ''
      let payload
      try {
        for await (const chunk of request) body += chunk
        payload = JSON.parse(body)
      } catch {
        response.writeHead(400).end('{}')
        return
      }
      const { model, response_format: format } = payload ?? {}
      const json = format?.type === 'json_schema' && format.json_schema?.strict === true
      calls.push([model, json ? 'json' : 'text'])
      const message = { role: 'assistant', content: json ? jsonReplies.shift() : 'OK' }
      response.end(JSON.stringify({ model, choices: [{ message, finish_reason: 'stop' }] }))
      return
    }
    calls.push('unexpected route')
    response.writeHead(404).end('{}')
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  return { server, calls, url: `http://127.0.0.1:${server.address().port}/v1` }
}

export async function verifyModelSettings({ page, evaluate, eventually, root, runtimePort }) {
  const read = (expression) => evaluate(page, `(async () => (${expression}))()`)
  const node = (id) => `document.querySelector('[data-testid="${id}"]')`
  const wait = (description, expression) => eventually(description, () => read(expression), 8_000)
  const ready = (id) => wait(`${id} enabled`, `${node(id)}?.matches(':enabled') && ${node(id)}.getClientRects().length`)
  const click = async (id) => {
    await ready(id)
    await read(`${node(id)}.click()`)
  }
  const fill = async (id, value) => {
    await ready(id)
    await read(`(() => {
      const input = ${node(id)}
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, ${JSON.stringify(value)})
      input.dispatchEvent(new Event('input', { bubbles: true }))
    })()`)
  }
  const choose = async (id, value) => {
    await ready(id)
    assert.equal(await read(`(() => {
      const select = ${node(id)}
      select.value = ${JSON.stringify(value)}
      if (select.selectedIndex < 0) return false
      select.dispatchEvent(new Event('change', { bubbles: true }))
      return true
    })()`), true, `${id} has the requested option`)
  }
  const capture = async (name) => {
    await waitForMotion(read)
    const { data } = await page.send('Page.captureScreenshot', { format: 'png' })
    await writeFile(join(root, 'out', `model-settings-${name}.png`), Buffer.from(data, 'base64'))
  }
  const press = async (key, windowsVirtualKeyCode) => {
    for (const type of [key === 'Enter' ? 'keyDown' : 'rawKeyDown', 'keyUp']) {
      await page.send('Input.dispatchKeyEvent', { type, key, code: key, windowsVirtualKeyCode, text: type === 'keyDown' ? '\r' : '' })
    }
  }
  const motion = value => page.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value }] })

  async function checkComposerMenus(width, height) {
    const narrow = width === 470
    await page.send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: false })
    await wait('composer resized', `innerWidth === ${width} && innerHeight === ${height} && document.querySelector('.sidebar').hidden === ${narrow}`)
    await waitForMotion(read)
    for (const name of ['access', 'model']) {
      const trigger = node('task-' + name), panel = node('task-' + name + '-menu')
      await read(`${trigger}.focus()`)
      await press('ArrowDown', 40)
      await wait('checked option focused in ' + name, `${panel}?.querySelector('[aria-checked=true]')?.matches(':focus') &&
        !!${panel}.querySelector('[aria-checked=false]')`)
      if (narrow) await press('ArrowUp', 38)
      else await press('ArrowDown', 40)
      const target = `${panel}.querySelector('[aria-checked=false]')`
      await wait('alternate option focused in ' + name, `${target}.matches(':focus-visible')`)
      await waitForMotion(read)
      const point = await read(`(() => {
        const box = ${panel}.getBoundingClientRect(), button = ${trigger}.getBoundingClientRect()
        const edge = '${name}' === 'model' ? 'right' : 'left'
        const rect = ${target}.getBoundingClientRect()
        const x = rect.left + rect.width / 2, y = rect.top + rect.height / 2
        return box.top >= document.querySelector('.composer').getBoundingClientRect().bottom &&
          Math.abs(box[edge] - button[edge]) <= 4 && box.left >= 0 && box.right <= innerWidth &&
          box.top >= 0 && box.bottom <= innerHeight && ${target}.contains(document.elementFromPoint(x, y)) &&
          [${panel}, document.querySelector('.composer'), document.querySelector('#main-content')].every(
            element => element.scrollWidth <= element.clientWidth + 1) && { x, y }
      })()`)
      assert.ok(point, `${name} menu aligned, visible and unobstructed at ${width}px`)
      await page.send('Input.dispatchMouseEvent', { type: 'mouseMoved', ...point })
      await wait('option hover in ' + name, `${target}.matches(':hover')`)
      await capture(name + '-' + width)
      if (narrow) await press('Escape', 27)
      else await press('Enter', 13)
      await wait('focus returns to ' + name, `${trigger}.ariaExpanded === 'false' && ${trigger}.matches(':focus')`)
    }
    await wait('alternate pinned with full access', `${node('task-model')}.dataset.modelId === 'demo-alpha' &&
      ${node('task-access')}.dataset.access === 'full'`)
  }
  const channels = '(await window.openPilot.listModelChannels({})).data.channels'
  const routes = '(await window.openPilot.getModelRouting({})).data'
  const anonymous = await fetch(`http://127.0.0.1:${runtimePort}/v1/models/channels/list`, {
    method: 'POST', body: '{}', signal: AbortSignal.timeout(2_000),
  })
  assert.equal(anonymous.status, 401)
  await anonymous.body?.cancel()
  assert.equal(await read(`${channels}.length`), 0, 'Only run in a fresh, isolated profile')
  const { server, calls, url } = await modelFixture()
  try {
    await page.send('Page.bringToFront')
    await page.send('Emulation.setFocusEmulationEnabled', { enabled: true })
    await motion('reduce')
    await click('nav-settings')
    await click('settings-models')
    await fill('model-name', '本地演示渠道')
    await fill('model-url', url)
    await fill('model-id', 'demo-alpha')
    await click('settings-general')
    await click('settings-back')
    await ready('model-save')
    assert.equal(await read(`${node('model-id')}.value`), 'demo-alpha', 'Returning keeps unsaved model edits in view')
    assert.equal(await read(`${channels}.length`), 0, 'Unsaved channel stays local to the editor')
    await click('model-save')
    const id = await wait('channel saved in Runtime', `${channels}[0]?.id`)
    await ready('model-key')
    assert.equal(await read(`${channels}[0].base_url`), url)
    assert.equal(await read(`${channels}[0].api_key_reference`), null)
    assert.equal(await read(`${node('model-key-status')}.textContent`), '未设置密钥')
    assert.equal(await read(`document.querySelector('input[type=password]') === null`), true)
    const rejected = await read(`window.openPilot.setModelCredential({channel_id:'${id}',api_key:''})`)
    assert.equal(rejected.error?.code, 'CREDENTIAL_INPUT_REQUIRES_MAIN')
    assert.deepEqual(calls, [], 'Saving a channel must not contact the model service')

    await click('model-fetch')
    await choose('model-choices', 'demo-beta')
    await wait('model selection updates the draft', `${node('model-id')}.value === 'demo-beta'`)
    await click('model-save')
    await wait('updated model persisted', `${channels}[0]?.model_id === 'demo-beta'`)
    assert.deepEqual(calls, ['list'])
    for (const [probe, expected] of [['text', '通过'], ['json', '未通过'], ['json', '通过']]) {
      await click(`model-test-${probe}`)
      await wait(`${probe} probe renders ${expected}`, `${node('model-result-' + probe)}?.textContent === '${expected}'`)
      if (expected === '未通过') {
        assert.match(await read(`${node('model-notice')}.textContent`), /MODEL_JSON_INVALID/)
        assert.equal(calls.length, 3, 'Invalid JSON does not cause an automatic retry')
      }
    }

    await choose('model-default', id)
    await wait('default route persisted', `${routes}.default_channel_id === '${id}'`)
    await click('settings-back')
    await wait('saved model immediately available on home', `${node('task-model')}?.dataset.modelId === 'demo-beta' &&
      ${node('task-mode')}.dataset.mode === 'auto' && ${node('task-access')}.dataset.access === 'confirm'`)
    await waitForMotion(read)
    // Sample on the opening frame: checking only after a settled screenshot would miss motion.
    assert.ok(await read(`(async () => {
      ${node('task-access')}.click()
      await new Promise(requestAnimationFrame)
      const panel = ${node('task-access-menu')}
      return matchMedia('(prefers-reduced-motion: reduce)').matches && panel?.getClientRects().length &&
        !panel.getAnimations({ subtree: true }).some(a => a.effect?.getComputedTiming().duration > 1)
    })()`), 'Reduced motion opens the permissions menu without animation')
    await press('Escape', 27)
    await wait('reduced motion menu dismissed', `${node('task-access')}.ariaExpanded === 'false'`)
    await motion('no-preference')
    await read(`${node('goal-input')}.focus()`)
    await page.send('Input.insertText', { text: '请把今天的会议记录整理成待办清单，按负责人分组。' })
    await checkComposerMenus(1344, 860)
    await checkComposerMenus(470, 580)
    await page.send('Emulation.clearDeviceMetricsOverride')
    await motion('reduce')
    await wait('sidebar restored', "!document.querySelector('.sidebar').hidden")
    console.info('PASS Composer menus: keyboard, hover, alignment, selection and Escape at 1344×860 and 470×580')
    await click('nav-settings')
    await click('settings-models')
    await page.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 1120, deviceScaleFactor: 1, mobile: false })
    await ready('model-default')
    await read(`${node('model-roles')}.querySelector('summary').click()`)
    await wait('roles expanded', `${node('model-roles')}.open`)
    const role = node('model-role-planning')
    await ready('model-role-planning')
    const centerRole = () => read(`(() => {
      const select = ${role}
      select.scrollIntoView({ block: 'nearest', behavior: 'instant' })
      select.focus()
      const box = select.getBoundingClientRect()
      return { x: box.x + box.width / 2, y: box.y + box.height / 2 }
    })()`)
    async function checkPicker(name) {
      await waitForMotion(read)
      const point = await centerRole()
      await page.send('Input.dispatchMouseEvent', { type: 'mouseMoved', ...point })
      await wait('hover and focus visible on role selector', `${role}.matches(':hover:focus')`)
      for (const type of ['mousePressed', 'mouseReleased']) {
        await page.send('Input.dispatchMouseEvent', { type, button: 'left', clickCount: 1, ...point })
      }
      await wait('planning dropdown expanded', `${role}.matches(':open')`)
      await press('End', 35)
      await wait('planning channel focused', `${role}.options[1].matches(':focus-visible')`)
      assert.equal(await read(`(() => {
        const box = ${role}.getBoundingClientRect()
        return box.height < 48 && Array.from(${role}.options).every(option => {
          const rect = option.getBoundingClientRect()
          return rect.top >= 0 && rect.bottom <= innerHeight && rect.left >= 0 && rect.right <= innerWidth &&
            Math.abs(box.left - rect.left) <= 8 && Math.abs(box.right - rect.right) <= 8
        })
      })()`), true, 'Picker options fit the window and match the trigger')
      await capture(name)
    }
    await checkPicker('expanded')
    await press('Enter', 13)
    await wait('keyboard selected planning channel', `${routes}.roles.planning === '${id}' && ${role}.value === '${id}'`)
    await ready('model-role-planning')
    await centerRole()
    await capture('roles')
    await choose('model-role-planning', '')
    await wait('planning inherits default again', `${routes}.roles.planning === null`)
    await click('model-delete')
    await wait('referenced channel cannot be deleted', `${node('model-settings')}.textContent.includes('解除引用') && !${node('model-confirm')}`)
    await choose('model-default', '')
    await wait('default route cleared', `${routes}.default_channel_id === null`)

    await page.send('Emulation.setDeviceMetricsOverride', { width: 470, height: 820, deviceScaleFactor: 1, mobile: false })
    await read(`${role}.scrollIntoView({block:'center',behavior:'instant'})`)
    await checkPicker('narrow-expanded')
    await press('Escape', 27)
    await wait('narrow menu dismissed', `!${role}.matches(':open')`)

    await click('model-enabled')
    await click('model-save')
    await wait('channel disabled', `${channels}[0]?.enabled === false`)
    await ready('model-delete')
    assert.equal(await read(`${node('model-result-json')}.textContent`), '未测试', 'Changed configuration drops old probe results')
    const disabled = await read(`window.openPilot.testModelChannel({channel_id:'${id}'})`)
    assert.equal(disabled.error?.code, 'CHANNEL_DISABLED')
    await click('model-delete')
    await ready('model-cancel')
    await read(`${node('model-cancel')}.scrollIntoView({block:'center',behavior:'instant'})`)
    assert.equal(await read(`document.documentElement.scrollWidth <= innerWidth &&
      [${node('model-confirm')}, ${node('model-cancel')}, ${node('model-settings')}].every(element => {
        const box = element.getBoundingClientRect()
        return box.left >= 0 && box.right <= innerWidth && element.scrollWidth <= element.clientWidth + 1
      })`), true, 'Confirmation stays inside the narrow viewport')
    await capture('narrow')
    await click('model-cancel')
    assert.equal(await read(`${channels}.length`), 1)
    await click('model-delete')
    await click('model-confirm')
    await wait('channel deleted', `${channels}.length === 0`)
    await click('settings-back')
    await wait('deleted selection drops full access and returns to manual mode', `
      !${node('task-model')}.disabled && !${node('task-model')}.dataset.modelId &&
      ${node('task-mode')}.dataset.mode === 'manual' && ${node('task-access')}.dataset.access === 'confirm'`)
    assert.deepEqual(calls, ['list', ['demo-beta', 'text'], ['demo-beta', 'json'], ['demo-beta', 'json'], 'list'], 'Only explicit probes and model lists contact the fixture')
    assert.equal(await read('(await window.openPilot.listAgentTasks({})).data.tasks.length'), 0)
    console.info('PASS Model settings: authenticated channel CRUD, loopback model list, text + JSON probes, default + role inheritance, keyboard, hover, 470px confirmation, disabled channel and no Agent tasks')
  } finally {
    const closed = once(server, 'close')
    server.close()
    server.closeAllConnections()
    await closed
  }
}
