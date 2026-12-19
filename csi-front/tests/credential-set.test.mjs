import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import * as Vue from 'vue'
import { renderToString } from 'vue/server-renderer'
import { compileScript, parse } from 'vue/compiler-sfc'
import * as helpers from '../src/utils/credentialSet.js'

/**
 * 加载实际组件，将网络替换为只记录提交内容的模拟接口。
 * @param {string} scope 账号或平台。
 * @param {boolean} mobile 是否使用移动面板。
 * @returns {object} 组件、事件与请求记录。
 */
async function panel(scope, mobile) {
  const file = new URL('../src/components/platform/CredentialManager.vue', import.meta.url)
  const { descriptor } = parse(readFileSync(file, 'utf8'))
  const script = compileScript(descriptor, { id: 'credential-manager' })
  const code = script.content.replace(/^import[^\n]+\n/gm, '').replace('export default', 'return')
    .replaceAll('import.meta.env.VITE_API_BASE_URL', "'https://example.test'")
  const calls = [], events = []
  const data = {
    key_ready: true, field_names: ['token', 'old'], required_fields: [], revision: 4,
    status: 'configured', enabled: true, adapter_registered: false, expires_at: null,
  }
  const platformApi = {
    async credentialStatus() { return { data } },
    async changeCredentials(...args) {
      calls.push(args)
      return { data: { ...data, revision: 5 } }
    },
  }
  const modal = { inheritAttrs: false, setup: (_, { slots }) => () => [slots.default(), slots.footer()] }
  const bindings = {
    ...helpers, computed: Vue.computed, ref: Vue.ref, onBeforeUnmount() {}, onMounted() {}, onDeactivated() {},
    ElMessage: { success() {} }, ElDialog: modal, Icon: { render: () => null }, MobileSheet: modal, platformApi,
    formatDateTime: value => value, window: { isSecureContext: true },
  }
  const component = new Function(...Object.keys(bindings), code)(...Object.values(bindings))
  const props = { scope, mobile, name: '测试', resourceId: 'item', compact: false }
  const state = component.setup(props, {
    expose() {}, emit: event => events.push(event),
  })
  state.openPanel()
  await Vue.nextTick()
  const render = Vue.compile(descriptor.template.content, { bindingMetadata: script.bindings })
  const view = Vue.proxyRefs({ ...props, ...state })
  return {
    state, calls, events, platformApi,
    async html() {
      const app = Vue.createSSRApp({ render: () => render(view, [], props, view, {}, {}) })
      app.component('el-button', { inheritAttrs: false, setup: (_, { slots }) => () => slots.default() })
      app.component('el-input', { render: () => null })
      return renderToString(app)
    },
  }
}

test('单层文件支持整数编号、字符串和多行文本，拒绝重复、嵌套和精度丢失', () => {
  const parseFile = helpers.parseCredentialFile
  assert.deepEqual(parseFile('{"api_id":123,"api_hash":"001","user.key":"a\\nb"}'), [
    { name: 'api_id', value: '123' }, { name: 'api_hash', value: '001' }, { name: 'user.key', value: 'a\nb' },
  ])
  for (const input of ['{}', '[]', '{"a":2,"a":1}', '{"a":2,"A":1}', '{"bad key":"x"}',
    '{"k":9007199254740993}', '{"key":{}}', '{"k":true}', '{"k":" "}', '{"k":not-a-secret}']) {
    assert.throws(() => parseFile(input), err => !err.message.includes('not-a-secret'))
  }
  assert.equal(helpers.credentialPayload({ revision: 1 }, [{ name: 'a', value: '  v ' }], '').fields[0].value, '  v ')
  assert.throws(() => helpers.credentialPayload({}, [{ name: 'x', value: 'v' }], '2020-01-01T01:00'))
})

test('桌面端导入与手动编辑只提交修改项，移除可撤销，提交后丢弃草稿', async () => {
  const { state, calls, events, html } = await panel('platform', false)
  assert.match(state.entryHint.value, /尚未接入/)
  state.edit()
  state.addFields(['api_id', 'api_hash'])
  state.addFields(['api_id'])
  const target = { files: [{ size: 50, async text() { return '{"api_id":123,"api_hash":"fake-value"}' } }] }
  await state.importFile({ target })
  assert.equal(target.value, '')
  assert.equal(state.rows.value.length, 4)
  state.removeRow(1)
  state.removeRow(1)
  assert.equal(state.rows.value[1].remove, false)
  state.removeRow(1)
  state.review()
  const preview = await html()
  assert.match(preview, /api_id、api_hash/)
  assert.doesNotMatch(preview, /fake-value/)
  assert.equal(calls.length, 0)
  state.back()
  state.review()
  await state.submit()
  assert.deepEqual(calls, [['platform', 'item', {
    action: 'save', revision: 4, fields: [{ name: 'api_id', value: '123' }, { name: 'api_hash', value: 'fake-value' }], remove: ['old'],
  }]])
  assert.deepEqual(events, ['changed'])
  assert.equal(state.pending.value, null)
  assert.deepEqual(state.rows.value, [])
})

test('移动端个人多行凭据只发往账号接口，冲突后不重放，关闭清除输入', async () => {
  const { state, platformApi, html } = await panel('account', true)
  assert.equal(state.privateScope, true)
  state.edit()
  await state.importFile({ target: { files: [{ size: 131073 }] } })
  assert.match(state.error.value, /128 KiB/)
  state.addFields(['session'])
  state.pasteValue({ preventDefault() {}, clipboardData: { getData: () => 'line1\r\nline2' } }, state.rows.value[2])
  state.review()
  const preview = await html()
  assert.match(preview, /credentials handheld/)
  assert.doesNotMatch(preview, /line1|line2/)
  const attempts = []
  platformApi.changeCredentials = async (scope, id, change) => {
    attempts.push([scope, id, change.fields[0].value])
    throw { response: { data: { code: 240903 } } }
  }
  await state.submit()
  await state.submit()
  assert.deepEqual(attempts, [['account', 'item', 'line1\nline2']])
  assert.equal(state.stale.value, true)
  state.closePanel()
  assert.equal(state.pending.value, null)
  assert.equal(state.rows.value.length, 0)
})

test('手动搜索面板区分平台共享授权头和个人 Cookie', async () => {
  for (const scope of ['account', 'platform']) {
    const { state, html } = await panel(scope, scope === 'account')
    state.info.value.collector_site = 'twitter'
    const overview = await html()
    assert.match(overview, scope === 'account' ? /auth_token 和 ct0/ : /Bearer 前缀/)
    assert.doesNotMatch(overview, /尚未接入认证适配器/)
  }
})

test('停用、启用和清空均需确认，只发送动作和版本', async () => {
  for (const action of ['disable', 'enable', 'clear']) {
    const { state, calls } = await panel('account', true)
    state.confirmAction(action)
    assert.equal(calls.length, 0)
    await state.submit()
    assert.deepEqual(calls, [['account', 'item', { action, revision: 4 }]])
  }
})
