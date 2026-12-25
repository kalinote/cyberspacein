import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { crc32 } from 'node:zlib'
import { setImmediate as tick } from 'node:timers/promises'
import * as Vue from 'vue'
import { sameLocation, publicMedia, mediaMap } from '../src/utils/managedMedia.js'
import { normalizePostMedia } from '../src/utils/postMedia.js'
import { PERM } from '../src/utils/permissions.js'

const image = 'https://test.invalid/archive/content_resource/%E5%9B%BE.jpg?signature=a'
const match = [2, crc32('content_resource/图.jpg')]
const reference = { id: 'one', owner_id: 'a', field: 'media_resources', slot: '[0]', position: 2 }
const slot = { reference, match, actions: ['preview'], url: '/authorized/one' }

/**
 * 编译真实组合函数，注入受控网络和计时器，保留响应式会话与作用域销毁逻辑。
 * @param {string} name 组合函数文件名。
 * @param {object} bindings 权限上下文和依赖。
 */
function composable(name, bindings) {
  const script = readFileSync(new URL('../src/composables/' + name + '.js', import.meta.url), 'utf8')
    .replace(/^import .*$/gm, '').replaceAll('export ', '')
  const { ref, shallowRef, computed, watch, toValue, onScopeDispose } = Vue
  const args = { ref, shallowRef, computed, watch, toValue, onScopeDispose, ...bindings }
  return Function(...Object.keys(args), script + ';return ' + name)(...Object.values(args))
}

/**
 * 在独立的登录会话内执行文件读取逻辑，测试结束时确保计时器与取消句柄已释放。
 * @param {object} t 测试上下文。
 * @param {Function} owners 服务端解析函数。
 * @param {string} mode 服务器下发的灰度模式。
 */
function harness(t, owners, mode = 'managed') {
  const scope = Vue.effectScope()
  const account = Vue.reactive({ user: { uuid: 'u' }, sessionId: 's', authorizationVersion: 1 })
  const rows = Vue.ref([{ uuid: 'a' }])
  const safeMode = Vue.ref(false)
  const fileReading = Vue.ref({ mode, sources: mode === 'legacy' ? [] : ['post'] })
  const timers = new Map()
  const useManagedFiles = composable('useManagedFiles', {
    mediaMap, getAuthState: () => account, safeMode, fileApi: { owners }, fileReading,
    useFileEntry: () => Vue.ref(true), resolvingFileEntry: Vue.ref(false),
    batchPath: (ticket, id) => ticket.path + '/' + id,
    setTimeout: (fn, ms) => { timers.set(fn, ms); return fn },
    clearTimeout: fn => timers.delete(fn)
  })
  const view = scope.run(() => useManagedFiles('post', rows))
  t.after(() => { scope.stop(); assert.equal(timers.size, 0) })
  return { account, safeMode, rows, timers, view, scope, fileReading }
}

test('位置只接受同一业务记录、字段、槽位及已知路径，签名变化不影响替换', () => {
  assert.ok(sameLocation(image, match))
  assert.ok(sameLocation(image.replace('signature=a', 'signature=b'), match))
  assert.ok(!sameLocation(image + '/x', [3, match[1]]))
  assert.ok(!sameLocation('https://u:p@test.invalid/content_resource/图.jpg', match))
  assert.ok(!sameLocation('/bad%xx', match))
  const list = mediaMap([slot], true)
  assert.equal(list.bind('a', reference.field, '[0]', image), slot.url)
  assert.equal(list.bind('a', reference.field, '[1]', image), image)
  assert.equal(list.bind('a', reference.field, '[0]', image.replace('jpg', 'png')), image.replace('jpg', 'png'))
  assert.equal(list.bind('b', reference.field, '[0]', image), image)
  assert.equal(list.bind('a', 'files_urls', '[0]', image), image)
  assert.equal(list.bind('a', reference.field, '', image, true), slot.url)
  assert.equal(mediaMap([slot], false).bind('a', reference.field, '[0]', image), image)
  assert.equal(mediaMap([slot], false, true).bind('a', reference.field, '[0]', image), '')
})

test('已拒绝的海报不能回到视频内旧地址，私有文件不能从旧读路径公开', () => {
  const blocked = mediaMap([{ ...slot, blocked: true }], true)
  const post = { uuid: 'a', media_resources: [
    { media_id: 'v', role: 'poster', stored_url: image, type: 'image' },
    { media_id: 'v', poster_url: image, stored_url: 'https://test.invalid/movie.mp4' }
  ] }
  assert.equal(normalizePostMedia(post, blocked)[0].poster, '')
  assert.equal(normalizePostMedia(post, mediaMap([slot], true))[0].poster, slot.url)
  assert.equal(normalizePostMedia(post, mediaMap([], false, true))[0].poster, '')
  assert.equal(normalizePostMedia(post, mediaMap([], false))[0].poster, image)
  for (const path of ['files-private/x', 'analysis%2Fprivate/x', '/api/v1/files/content/id/preview', 'javascript:example', '%zz']) {
    assert.equal(publicMedia(path), '')
  }
  assert.equal(publicMedia(image), image)
  assert.equal(post.media_resources[0].stored_url, image)
})

test('并发版本和权限变化立即中止旧请求，迟到的响应不得回写', async t => {
  const pending = []
  const { view, rows, account, safeMode, scope } = harness(t, (data, signal) =>
    new Promise(resolve => pending.push({ data, signal, resolve })))
  assert.equal(view.waiting.value, true)
  rows.value = [{ uuid: 'b', content_version: 'v1' }]
  account.authorizationVersion++
  safeMode.value = true
  assert.equal(pending.length, 4)
  assert.ok(pending.slice(0, 3).every(task => task.signal.aborted))
  assert.equal(pending[3].data.owners[0].version, 'v1')
  pending[3].resolve({ data: { mode: 'managed', items: [] } })
  for (const task of pending.slice(0, 3)) task.resolve({ data: { mode: 'managed', items: [slot] } })
  await tick()
  assert.equal(view.waiting.value, false)
  assert.deepEqual(view.items.value, [])
  view.reload()
  scope.stop()
  assert.equal(pending.at(-1).signal.aborted, true)
})

test('分批解析按位置排序，旁路模式不签发客户端地址，旧模式不请求目录', async t => {
  const calls = []
  const { view, rows, fileReading } = harness(t, async data => {
    calls.push(data)
    const first = data.owners[0].owner_id === 'a'
    const item = data.cursor ? { ...slot, reference: { ...reference, position: 1 } } : slot
    return { data: { mode: 'compare', items: first ? [item] : [], cursor: first && !data.cursor ? 'c' : null } }
  }, 'legacy')
  fileReading.value = { mode: 'legacy', sources: [] }
  rows.value = Array.from({ length: 51 }, (_, i) => ({ uuid: i ? String(i) : 'a' }))
  const before = calls.length
  assert.equal(before, 0)
  fileReading.value = { mode: 'compare', sources: ['post'] }
  await tick()
  assert.deepEqual(calls.slice(before).map(call => call.owners.length), [50, 50, 1])
  assert.deepEqual(view.items.value.map(item => [item.reference.position, item.url]), [[1, ''], [2, '']])
  fileReading.value = { mode: 'legacy', sources: [] }
  rows.value = [{ uuid: 'new' }]
  assert.equal(calls.length, before + 3)
  assert.deepEqual(view.items.value, [])
})

test('批量地址续签失败只显示受限占位，恢复成功后沿用稳定路径', async t => {
  let calls = 0
  const { timers, view } = harness(t, async () => {
    if (++calls === 2) throw new Error('暂时不可用')
    return { data: { mode: 'managed', items: [slot], ticket: { path: '/preview', expires_at: new Date(Date.now() + 120000) } } }
  })
  await tick()
  const bind = () => view.mapping.value.bind('a', reference.field, '[0]', image)
  assert.equal(bind(), '/preview/one')
  await [...timers.keys()][0]()
  assert.equal(view.failed.value, true)
  assert.equal(bind(), '')
  await [...timers.keys()][0]()
  assert.equal(view.failed.value, false)
  assert.equal(bind(), '/preview/one')
})

test('退出后重新登录时同一用户的早期能力响应失效', async t => {
  const scope = Vue.effectScope()
  t.after(() => scope.stop())
  const pending = []
  const account = Vue.reactive({ user: { uuid: 'u' }, accessToken: 'first', sessionId: 's' })
  const useFileEntry = composable('useFileEntry', {
    PERM, getAuthState: () => account, hasPerm: () => true,
    fileApi: { capabilities: () => new Promise(resolve => pending.push(resolve)) }
  })
  const enabled = scope.run(() => useFileEntry())
  scope.run(() => useFileEntry())
  account.accessToken = ''
  account.accessToken = 'second'
  assert.equal(pending.length, 2)
  pending[1]({ data: { enabled: false } })
  pending[0]({ data: { enabled: true } })
  await tick()
  assert.equal(enabled.value, false)
})
