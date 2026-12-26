import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import * as Vue from 'vue'
import { parse, compileScript, compileTemplate } from 'vue/compiler-sfc'
import * as files from '../src/utils/files.js'
import { PERM } from '../src/utils/permissions.js'

/**
 * 编译真实组件，用受控接口替换网络，保留页面响应式数据及事件。
 * @param {string} path 组件文件名。
 * @param {object} api 本次测试的接口行为。
 * @param {object} props 组件初始状态。
 * @returns {object} 组件状态和发出的事件。
 */
function setup(path, api, props = {}) {
  const source = readFileSync(new URL('../src/' + path + '.vue', import.meta.url), 'utf8')
  const { descriptor, errors } = parse(source)
  assert.deepEqual(errors, [])
  const script = compileScript(descriptor, { id: path })
  const template = compileTemplate({ source: descriptor.template.content, id: path, filename: path })
  assert.deepEqual(template.errors, [])
  const code = script.content.replace(/^import[\s\S]*?from\s+['"][^'"]+['"];?\r?\n/gm, '').replace('export default', 'return')
  const events = []
  const noop = () => {}
  const mocks = Object.fromEntries(script.imports ? Object.keys(script.imports).map(name => [name, noop]) : [])
  const bindings = {
    ...mocks, ...files, PERM, fileApi: api, ref: Vue.ref, computed: Vue.computed, watch: Vue.watch,
    nextTick: Vue.nextTick, safeMode: Vue.ref(false), getAuthState: () => ({ authorizationVersion: 1 }),
    useMobileViewport: () => ({ isMobile: Vue.ref(true) }),
    useRoute: () => ({ name: 'files', params: {}, query: {} }), useRouter: () => ({}),
    ElMessage: { warning: message => events.push(['warning', message]) }
  }
  const component = Function(...Object.keys(bindings), code)(...Object.values(bindings))
  const state = component.setup(Vue.reactive(props), { expose: noop, emit: (...args) => events.push(args) })
  return { state, events }
}

test('文件筛选统一字节、毫秒和当地自然日，并剔除未授权的自定义键', () => {
  const query = files.fileQuery({
    duration_min: '1.25', size_min: '0.5', size_max: '1', file_type: 'video', platform: ' 平台 ',
    start: '2026-02-01', end: '2026-02-01', key: '不能指定对象键', size: -1
  }, ' 文件 ')
  assert.deepEqual(query, {
    name: '文件', platform: '平台', size_min: 524288, size_max: 1048576, duration_min: 1250, file_type: 'video',
    start: new Date(2026, 1, 1).toISOString(), end: new Date(2026, 1, 2).toISOString()
  })
  assert.deepEqual(files.fileQuery({}, 'A'.repeat(64)), { sha256: 'A'.repeat(64) })
  assert.deepEqual(files.fileQuery({ size_max: 0 }, ''), { size_max: 0 })
  assert.deepEqual(files.fileQuery({ is_orphan: true }, ''), { is_orphan: true })
  assert.deepEqual(files.fileQuery({ is_orphan: false }, ''), { is_orphan: false })
  assert.deepEqual(files.fileQuery({ is_orphan: '' }, ''), {})
  assert.throws(() => files.fileQuery({ size_min: 1, size_max: 0 }, ''), /下限/)
  assert.throws(() => files.fileQuery({ duration_max: -1 }, ''), /非负数/)
  assert.throws(() => files.fileQuery({ start: 'bad' }, ''), /有效日期/)
})

test('显示名称、大小和来源使用可见的业务字段，消息回到实体编号', () => {
  assert.equal(files.formatBytes(null), '大小未知')
  assert.equal(files.formatBytes(0), '0 B')
  assert.equal(files.formatBytes(1048576), '1 MiB')
  const reference = { owner_type: 'message', owner_id: 'abc123', message_id: 11, role: 'poster', position: 0 }
  assert.equal(files.sourcePath(reference), '/details/message/abc123')
  assert.equal(files.sourcePath({ owner_type: 'manual', owner_id: 'abc' }), '')
  assert.equal(files.sourcePath({ owner_type: 'wiki', owner_id: 'a/b' }), '/details/wiki/a%2Fb')
  assert.equal(files.fileName({ reference }), '消息 · 视频海报 1')
  assert.equal(files.fileName({ reference: { ...reference, name: '海报.jpg' } }), '海报.jpg')
})

test('文件库权限与后端清单匹配，原有页面保留独立的读取授权', () => {
  const registry = readFileSync(new URL('../../csi-back/app/core/permissions.yml', import.meta.url), 'utf8')
  const keys = [...Object.values(PERM.pages.files), ...Object.values(PERM.operations.files).flatMap(Object.values)]
  assert.equal(new Set(keys).size, 9)
  for (const key of keys) assert.ok(registry.includes('code: "' + key + '"'), key)
  assert.equal(PERM.operations.files.reference.update, 'operation:files:reference:update')
  assert.notEqual(PERM.operations.files.preview.read, PERM.operations.files.download.execute)
})

test('关闭文件库时不发起检索、详情或存储请求', async () => {
  let requested = false
  const { state } = setup('views/Files', {
    capabilities: async () => ({ data: { enabled: false } }),
    search: async () => { requested = true }
  })
  await state.init()
  await state.fetchPage()
  assert.equal(requested, false)
  assert.equal(state.caps.value.enabled, false)
})

test('慢请求和离开页面后的响应不能覆盖当前文件列表', async () => {
  const pending = []
  const { state } = setup('views/Files', {
    search: (data, references, signal) => new Promise(resolve => pending.push({ data, references, signal, resolve }))
  })
  state.caps.value = { enabled: true }
  const previous = state.fetchPage()
  state.appliedTerm.value = '第二个'
  const next = state.fetchPage()
  assert.equal(pending[0].signal.aborted, true)
  assert.equal(pending[1].data.name, '第二个')
  pending[1].resolve({ data: { items: [{ id: 'b' }], cursor: 'next' } })
  pending[0].resolve({ data: { items: [{ id: 'a' }] } })
  await Promise.all([previous, next])
  assert.equal(state.items.value[0].id, 'b')
  const extra = state.fetchPage(true)
  assert.equal(pending[2].data.cursor, 'next')
  state.deactivate()
  pending[2].resolve({ data: { items: [{ id: 'c' }] } })
  await extra
  assert.equal(state.items.value.length, 0)
})

test('恢复待校验任务只执行确认步骤，移动端不会再次发送文件', async () => {
  const calls = []
  const { state, events } = setup('components/files/FileUploads', {
    uploads: async () => ({ data: { items: [] } }),
    progress: async id => ({ data: { id, status: 'staged' } }),
    complete: async id => { calls.push(id); return { data: { file_id: 'file123' } } }
  }, { mobile: true })
  const task = { id: 'upload1', file: { name: 'a.mp4' } }
  await state.start(task)
  assert.equal(task.fileId, 'file123')
  assert.deepEqual(calls, ['upload1'])
  assert.deepEqual(events, [['changed']])
  state.resume({ name: 'a.zip', size: 123 }, { name: 'b.zip', size: 123 })
  assert.equal(events.at(-1)[0], 'warning')
})

test('维护视图仅展示符合任务状态的操作，不允许从界面重放核验或撤回', () => {
  const { state } = setup('components/files/FileMaintenance', {})
  assert.deepEqual(state.options({ status: 'running', requested: 'cancel' }), [])
  assert.deepEqual(state.options({ status: 'failed', error: 'plan_changed' }), [])
  assert.deepEqual(state.options({ status: 'paused' }), ['resume', 'cancel'])
  assert.deepEqual(state.options({ status: 'succeeded', command: 'references' }), ['repeat'])
  assert.deepEqual(state.options({ status: 'succeeded', command: 'verify' }), [])
  assert.deepEqual(state.options({ status: 'succeeded', command: 'revert-catalog' }), [])
})
