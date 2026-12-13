import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { computed, ref } from 'vue'

/** 在隔离的生命周期和请求环境中运行组合函数。 */
function loadComposable(name, bindings) {
  const source = readFileSync(new URL(`../src/composables/${name}.js`, import.meta.url), 'utf8')
    .replace(/^import .*$/gm, '').replace('export function', 'return function')
  return new Function(...Object.keys(bindings), source)(...Object.values(bindings))
}

test('统计按权限读取，支持两种响应，忽略缓存页离开后的旧请求', async () => {
  let activate, deactivate, resolve
  const stale = new Promise(done => { resolve = done })
  const overview = loadComposable('useOverviewCounts', {
    ref, hasPerm: code => code === 'read', onMounted() {},
    onActivated: fn => { activate = fn }, onDeactivated: fn => { deactivate = fn }
  })
  let loads = 0
  const { counts } = overview([
    { permission: 'read', fetch: () => ++loads === 1 ? stale : Promise.resolve({ total: 0 }), fields: { a: 'total' } },
    { permission: 'read', fetch: async () => ({ data: { running: 3 } }), fields: { b: 'running' } },
    { permission: 'none', fetch: () => assert.fail('未授权时不应请求') }
  ])
  activate()
  deactivate()
  activate()
  resolve({ total: 42 })
  await Promise.resolve()
  assert.deepEqual(counts.value, { a: 0, b: 3 })
})

test('安全内容冲突保留草稿，成功后更新版本且不覆盖后续输入', async () => {
  const save = loadComposable('useSafeContentSave', {
    ref, computed, ElMessageBox: { confirm: async () => {} }, ElMessage: { success() {} }
  })
  const record = ref({ safe_content_version: 'v1' })
  const draft = ref('第一版')
  const api = { saveSafeContent: async () => { throw new Error('版本冲突') } }
  const state = save(api, ref('文章'), record, draft)
  await state.handleSaveSafeContent()
  assert.equal(record.value.safe_content_version, 'v1')
  assert.equal(draft.value, '第一版')
  let submitted
  api.saveSafeContent = async (id, data) => {
    submitted = [id, data]
    draft.value = '继续编辑'
    return { data: { safe_content_version: 'v2', safe_raw_content: '第一版' } }
  }
  await state.handleSaveSafeContent()
  assert.deepEqual(submitted, ['文章', { content: '第一版', version: 'v1' }])
  assert.equal(record.value.safe_content_version, 'v2')
  assert.equal(draft.value, '继续编辑')
  assert.equal(state.savingContent.value, false)
})
