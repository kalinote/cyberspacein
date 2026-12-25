import test from 'node:test'
import assert from 'node:assert/strict'
import { returnToPage } from '../src/utils/pageBack.js'

/** """模拟站内历史和页面权限，记录唯一一次返回操作。""" */
function navigate(path, { back, params = {}, allowed = [], mobile = false } = {}) {
  const actions = []
  const router = {
    options: { history: { state: { back } } },
    currentRoute: { value: { path, fullPath: path, params, query: { view: 'refs' }, name: path.split('/')[1] } },
    resolve: target => ({
      name: target.slice(1), matched: target === '/missing' ? [] : [{}],
      meta: { requiresAuth: true, pagePermission: target.split('?')[0] },
    }),
    back: () => actions.push('back'),
    replace: target => actions.push(target),
  }
  const handled = returnToPage(router, p => allowed.includes(p), mobile)
  assert.equal(actions.length, Number(handled))
  return actions[0]
}

test('返回有效站内来源，保留检索条件与滚动历史', () => {
  assert.equal(navigate('/files', { back: '/search?q=abc', allowed: ['/search'] }), 'back')
})

test('文件详情回到引用视图，直接打开也不跳出文件库', () => {
  const params = { fileId: 'a'.repeat(32) }
  const path = '/files/' + params.fileId
  for (const mobile of [true, false]) {
    assert.equal(navigate(path, { params, mobile, back: '/files?view=refs' }), 'back')
    assert.deepEqual(navigate(path, { params, mobile }), { path: '/files', query: { view: 'refs' } })
  }
})

test('无来源或失权时返回有权访问的上级，排除登录、外部及无效地址', () => {
  for (const back of [null, '/403', '/login', '/missing', '/restricted', '//outside', '/action/tasks']) {
    assert.equal(navigate('/action/tasks', { back, allowed: ['/403', '/login', '/missing', '/action', '/action/tasks', '/'] }), '/action')
  }
  assert.equal(navigate('/files', { allowed: ['/'] }), '/')
  assert.equal(navigate('/details/wiki/id', { allowed: ['/target/wiki', '/'] }), '/target/wiki')
  assert.equal(navigate('/agent/tasks/id', { params: { taskId: 'id' }, allowed: ['/agent/tasks', '/'] }), '/agent/tasks')
})

test('手机直达子页面优先上级，无上级时沿用移动菜单的可见入口', () => {
  assert.equal(navigate('/action/runtime', { mobile: true, allowed: ['/action/tasks'] }), '/action/tasks')
  assert.equal(navigate('/files', { mobile: true }), undefined)
})
