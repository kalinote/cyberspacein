import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { messageDate, messageKindLabel, dayRange, mergeStream, splitMessage, messageAlbums, wholeSelection, searchCategories } from '../src/utils/message.js'
import * as Vue from 'vue'
import { compileScript, parse } from 'vue/compiler-sfc'
import { PERM } from '../src/utils/permissions.js'

/**
 * 执行真实页面状态与模板，隔离网络、生命周期和浏览器滚动。
 * @param {object} t 测试上下文。
 * @param {string} file 相对 src 的组件路径。
 * @param {object} options 接口、移动断点及组件属性。
 * @returns {object} 页面状态、虚拟节点遍历及消息记录。
 */
function pageHarness(t, file, options = {}) {
  const { descriptor } = parse(readFileSync(new URL(`../src/${file}`, import.meta.url), 'utf8'))
  const script = compileScript(descriptor, { id: file })
  const code = script.content.replace(/^import[\s\S]*?from\s+['"][^'"]+['"];?\r?\n/gm, '').replace('export default', 'return')
  const messages = []
  const hooks = []
  const events = []
  const props = Vue.reactive(options.props || {})
  const bindings = {
    useManagedFiles: () => ({ items: Vue.ref([]), mapping: Vue.ref({ bind: (_, field, slot, raw) => raw }) }),
    ref: Vue.ref, computed: Vue.computed, watch: Vue.watch, safeMode: Vue.ref(false),
    nextTick: Vue.nextTick, markRaw: Vue.markRaw, PERM, messageKindLabel, searchCategories,
    useRoute: () => Vue.reactive({ query: {}, params: { id: 'twitter-id' } }),
    useRouter: () => ({ push: path => events.push(path) }),
    useMobileViewport: () => ({ isMobile: Vue.ref(Boolean(options.mobile)) }),
    onMounted() {}, onBeforeRouteLeave() {}, onBeforeUnmount: fn => hooks.push(fn),
    hasPerm: options.hasPerm || (() => true), hasAny: () => true, guardPermission: () => true,
    formatDate: value => value, formatDateTime: value => value,
    sanitizeHtml: value => String(value || ''), plainExcerpt: value => String(value || ''), getCosUrl: value => value,
    messageApi: options.messageApi || { closeSnapshot() {} },
    platformApi: options.platformApi || {}, searchApi: options.searchApi || {}, highlightApi: {},
    ElMessage: Object.assign(value => messages.push(value), { error: value => messages.push(value), success: value => messages.push(value) }),
    ElNotification: value => messages.push(value),
    document: { getElementById: () => null }, window: { removeEventListener() {} },
    console: { error() {} },
  }
  for (const name of Object.keys(script.imports)) {
    if (!(name in bindings)) bindings[name] = { name }
  }
  const component = new Function(...Object.keys(bindings), code)(...Object.values(bindings))
  for (const [name, definition] of Object.entries(component.props || {})) {
    if (!(name in props)) props[name] = typeof definition?.default === 'function' ? definition.default() : definition?.default
  }
  const scope = Vue.effectScope()
  const page = scope.run(() => component.setup(props, { expose() {}, emit() {} }))
  const render = Vue.compile(descriptor.template.content, { bindingMetadata: script.bindings })
  t.mock.method(console, 'warn', () => {})
  t.after(() => { hooks.forEach(fn => fn()); scope.stop() })
  return {
    page, messages, events,
    nodes() {
      const state = Vue.proxyRefs({ ...props, ...page })
      const stack = [render(state, [], props, state, {}, {})]
      const nodes = []
      while (stack.length) {
        const node = stack.pop()
        if (Array.isArray(node)) { stack.push(...node); continue }
        if (!node || typeof node !== 'object') continue
        nodes.push(node)
        if (Array.isArray(node.children)) stack.push(...node.children)
        else if (node.children && typeof node.children === 'object') {
          for (const slot of Object.values(node.children)) {
            if (typeof slot === 'function') stack.push(slot())
          }
        }
      }
      return nodes
    },
  }
}

const results = ['post', 'article', 'forum'].map(entity_type => ({
  uuid: `${entity_type}-1`, entity_type, title: '情报标题', clean_content: '',
  platform: 'Twitter', platform_id: 'twitter-id', keywords: [], confidence: 1,
}))

test('桌面和手机搜索提交贴文筛选，并开放贴文、文章和论坛详情', async t => {
  const calls = []
  const { page, nodes } = pageHarness(t, 'views/Search.vue', {
    mobile: true,
    searchApi: { searchEntity: async params => { calls.push(params); return { code: 0, data: { items: results, total: 3 } } } },
  })
  page.categories.value = ['post']
  await page.performSearch()
  await Vue.nextTick()
  assert.deepEqual(calls[0].entity_type, ['post'])
  assert.match(page.mobileFilterSummary.value, /贴文/)
  assert.equal(page.getDetailRoute('post', 'post-1'), '/details/post/post-1')
  assert.ok(page.filterOptions.categories.some(item => item.value === 'post'))
  page.mobileSelectedResult.value = results[0]
  page.mobileResultActionsVisible.value = true
  for (const mobile of [true, false]) {
    page.isMobile.value = mobile
    const links = nodes().filter(node => node.type === 'router-link').map(node => node.props.to)
    assert.ok(links.includes('/details/article/article-1'))
    assert.ok(links.includes('/details/forum/forum-1'))
    assert.ok(links.includes('/details/post/post-1'))
  }
})

test('切换安全模式清除旧结果，两端隐藏筛选，模板与迟到响应不能恢复受限内容', async t => {
  const calls = []
  const { page, nodes } = pageHarness(t, 'views/Search.vue', {
    searchApi: { searchEntity: params => new Promise(resolve => calls.push({ params, resolve })) },
  })
  page.nsfwFilter.value = 2
  page.searchQuery.value = '测试'
  const old = page.performSearch()
  page.searchResults.value = results
  page.safeMode.value = true
  await Vue.nextTick()
  assert.equal(page.searchResults.value.length, 0)
  assert.equal(calls[1].params.nsfw, false)
  assert.equal(calls[1].params.keywords, '测试')
  calls[0].resolve({ code: 0, data: { items: results, total: 3 } })
  await old
  assert.equal(page.searchResults.value.length, 0)
  page.applyTemplateFilters({ rules: { nsfw: 2, aigc: 2 } })
  assert.equal(calls.at(-1).params.nsfw, false)
  assert.equal(calls.at(-1).params.aigc, true)
  assert.equal(page.getCurrentRules().nsfw, 0)
  assert.doesNotMatch(page.mobileFilterSummary.value, /NSFW/)
  for (const mobile of [true, false]) {
    page.isMobile.value = mobile
    assert.ok(!nodes().some(node => node.children === 'NSFW 内容' || node.props?.formatTooltip === page.formatNsfwTooltip || node.props?.['format-tooltip'] === page.formatNsfwTooltip))
  }
  page.safeMode.value = false
  await Vue.nextTick()
  assert.equal(calls.at(-1).params.nsfw, true)
})

test('平台关联情报按当前平台分页请求，桌面只保留已实现的详情入口', async t => {
  const calls = []
  const { page, nodes } = pageHarness(t, 'views/details/PlatformDetail.vue', {
    platformApi: { getPlatformDetail: async () => ({ code: 0, data: { id: 'twitter-id', name: 'Twitter' } }) },
    searchApi: { searchEntity: async params => { calls.push(params); return { code: 0, data: { items: results, total: 3 } } } },
  })
  await page.loadPlatformDetail()
  await Vue.nextTick()
  assert.equal(calls[0].platform, 'Twitter')
  assert.equal(calls[0].page_size, 5)
  assert.equal(page.intelligenceTotalResults.value, 3)
  const links = nodes().filter(node => node.type === 'router-link').map(node => node.props.to)
  assert.ok(links.includes('/details/article/article-1'))
  assert.ok(links.includes('/details/forum/forum-1'))
  assert.ok(links.includes('/details/post/post-1'))
})

test('手机平台关联情报可跳转贴文、文章和论坛详情', t => {
  const { page, nodes, events } = pageHarness(t, 'components/platform/MobilePlatformDetail.vue', {
    props: { platform: { uuid: 'twitter-id', type: 'post' }, buckets: [], intelligence: results },
  })
  page.plainText = value => String(value || '')
  const buttons = nodes().filter(node => node.type === 'el-button'
    && (Array.isArray(node.children) ? node.children : node.children?.default?.() || [])
      .some(child => child.children === '查看情报'))
  assert.equal(buttons.length, 3)
  buttons.forEach(button => button.props.onClick())
  assert.deepEqual(events.sort(), ['/details/article/article-1', '/details/forum/forum-1', '/details/post/post-1'])
})

test('平台关联情报接口报错时显示重试状态，不伪装为暂无数据', async t => {
  const { page, nodes } = pageHarness(t, 'views/details/PlatformDetail.vue', {
    searchApi: { searchEntity: async () => ({ code: 250002, message: '检索暂时不可用' }) },
  })
  page.platformDetail.value.name = 'twitter'
  await page.loadRelatedIntelligence()
  assert.equal(page.intelligenceError.value, '关联情报加载失败，请重试')
  assert.ok(nodes().some(node => node.props?.role === 'alert'))
})

test('缺少贴文读取权限时隐藏贴文入口，并保留有权限的文章入口', t => {
  for (const file of ['views/Search.vue', 'views/details/PlatformDetail.vue']) {
    const { page } = pageHarness(t, file, { hasPerm: code => code !== PERM.operations.content.post.read })
    assert.equal(page.getDetailRoute('post', 'post-1'), '')
    assert.equal(page.getDetailRoute('article', 'article-1'), '/details/article/article-1')
  }
})

test('桌面和手机默认检索全部类型，群组与消息只在实体类型中多选', async t => {
  const requests = []
  const { page, nodes } = pageHarness(t, 'views/Search.vue', {
    searchApi: { searchEntity: async params => { requests.push(params); return { code: 0, data: { items: results, total: 30 } } } },
  })
  await page.performSearch()
  assert.deepEqual(requests[0].entity_type, ['article', 'forum', 'post', 'message'])
  assert.deepEqual(requests[0].message_records, ['conversation', 'message'])
  for (const mobile of [false, true]) {
    page.isMobile.value = mobile
    page.showAdvancedFilters.value = !mobile
    page.mobileFiltersVisible.value = mobile
    page.mobileFilterDraft.value = page.getCurrentRules()
    const rendered = nodes()
    assert.ok(!rendered.some(node => node.props?.['aria-label'] === '快捷检索范围'))
    const choices = rendered.filter(node => mobile ? node.type === 'el-checkbox-button' : node.props?.id?.startsWith('cat-'))
    assert.deepEqual(choices.map(node => node.props.value).sort(), ['article', 'conversation', 'forum', 'message', 'post'])
    page.currentPage.value = 3
    const selected = mobile ? ['post', 'message'] : ['article', 'conversation']
    if (mobile) page.mobileFilterDraft.value.entityType = selected
    else page.categories.value = selected
    if (mobile) page.mobileFilterDraft.value.conversationVisibility = 'private'
    else page.conversationVisibility.value = 'public'
    page.applyFilters()
    assert.equal(requests.at(-1).page, 1)
    assert.deepEqual(requests.at(-1).entity_type, [selected[0], 'message'])
    assert.deepEqual(requests.at(-1).message_records, [selected[1]])
    assert.equal(requests.at(-1).conversation_visibility, mobile ? 'private' : 'public')
    await Vue.nextTick()
  }
  page.applyTemplateFilters({ rules: { entityType:['post'] } })
  assert.deepEqual(requests.at(-1).entity_type, ['post'])
  assert.equal(requests.at(-1).conversation_visibility, undefined)
  page.applyTemplateFilters({ rules: { entityType:['message'], conversationVisibility:'public' } })
  assert.equal(requests.at(-1).conversation_visibility, 'public')
})

test('群组和消息使用同一实体，只有消息附带上下文锚点', async t => {
  const requests = []
  const { page, nodes } = pageHarness(t, 'views/Search.vue', {
    searchApi: { searchEntity: async params => {
      requests.push(params)
      return { code: 0, data: { items: [{ ...results[0], entity_type: 'message', record_type: 'message',
        section: 'channel', conversation_id: '-91', message_type: 'voice', uuid: 'm' }], total: 1 } }
    } },
  })
  page.categories.value = ['message']
  await page.performSearch()
  assert.deepEqual(requests[0].entity_type, ['message'])
  assert.deepEqual(requests[0].message_records, ['message'])
  assert.equal(page.searchResults.value[0].section, '频道 · 语音')
  assert.ok(nodes().some(n => n.props?.to === '/details/message/telegram/-91?anchor=m'))
  page.categories.value = ['conversation']
  await page.performSearch()
  assert.deepEqual(requests[1].entity_type, ['message'])
  assert.deepEqual(requests[1].message_records, ['conversation'])
  assert.equal(page.getDetailRoute('message', 'x', { record_type: 'conversation', conversation_id: '-91' }), '/details/message/telegram/-91')
})

test('无消息权限时默认搜索保留原有范围', async t => {
  const requests = []
  const { page } = pageHarness(t, 'views/Search.vue', {
    hasPerm: code => code !== PERM.operations.content.message.read,
    searchApi: { searchEntity: async params => { requests.push(params); return { code: 0, data: { items: [], total: 0 } } } },
  })
  await page.performSearch()
  assert.equal(requests[0].message_records, undefined)
  assert.equal(requests[0].entity_type, undefined)
  assert.deepEqual(page.visibleCategories.value.map(option => option.value), ['article', 'forum', 'post'])
  assert.equal(page.getDetailRoute('message', 'm'), '')
})

test('名单观察和入库回执的 UTC 时间与同一瞬间的消息显示一致', () => {
  const stamp = '2026-12-26T14:39:21.491000'
  assert.equal(messageDate(stamp), messageDate(stamp + 'Z'))
  assert.equal(messageDate(stamp), messageDate('2026-12-26T22:39:21.491+08:00'))
  assert.equal(messageDate(null), '—')
})

test('聊天消息保留原文与重叠标注，跨页去重并按读取方向淘汰', () => {
  const text = '📎会议<附件>'
  const marks = [{ id: 'a', meta: {}, target: { textOffset: { start: 2, end: 4, text: '会议' } } }]
  const pieces = splitMessage(text, marks, '议<')
  assert.equal(pieces.map(p => p.text).join(''), text)
  assert.ok(pieces.some(p => p.mark === 'a' && p.match))
  assert.ok(!splitMessage('📎已编辑', marks).some(p => p.mark))
  const rows = ['1', '2', '3', '4'].map(uuid => ({ uuid }))
  assert.deepEqual(mergeStream(rows.slice(1), rows.slice(0, 2), true, 3), rows.slice(0, 3))
  assert.deepEqual(mergeStream(rows.slice(0, 3), rows.slice(2), false, 3), rows.slice(1))
  assert.equal(new Date(dayRange('2026-12-31').end).getFullYear(), 2027)
})

test('相册不跨会话，组合表情、特殊字符及过期标注保留完整原文', () => {
  const row = { conversation_id: '-11', media_group_id: '9', media_resources: [{ type: 'image' }] }
  const samples = [{ ...row, uuid: 'a' }, { ...row, uuid: 'b' }, { ...row, uuid: 'c', conversation_id: '-12' }]
  const grouped = messageAlbums(samples)
  assert.deepEqual(grouped.get('a'), samples.slice(0, 2))
  assert.deepEqual(grouped.get('c'), samples.slice(2))
  const text = '甲👨‍👩‍👧‍👦好[.*]'
  const marks = [{ id:'old', meta:{ content_stale:true }, target:{ textOffset:{ start:0, end:1, text:'甲' } } }]
  assert.deepEqual(wholeSelection(text, 2, 7), { start:1, end:12 })
  const parts = splitMessage(text, marks, '👧', [{ start:1, end:12, type:'emoji' }])
  assert.equal(parts.find(p => p.match).text, '👨‍👩‍👧‍👦')
  assert.equal(parts.find(p => p.match).type, 'emoji')
  assert.equal(parts.some(p => p.mark), false)
  assert.equal(splitMessage(text, [], '[.*]').filter(p => p.match)[0].text, '[.*]')
})

test('消息快照只在同一检索范围内复用并固定相对时间范围', async t => {
  const params = [], closed = []
  const { page } = pageHarness(t, 'views/Search.vue', {
    messageApi: { closeSnapshot: key => closed.push(key) },
    searchApi: { searchEntity: async request => {
      params.push(request)
      return { code:0, data:{ items:results, total:20, snapshot:'test-token' } }
    } },
  })
  page.timeRange.value = '7d'
  await page.performSearch()
  page.currentPage.value = 2
  await Vue.nextTick()
  assert.deepEqual(params.map(r => r.snapshot), ['start','test-token'])
  assert.equal(params[0].end_at, params[1].end_at)
  page.searchQuery.value = '其他'
  await page.performSearch({ resetPage:true })
  assert.equal(params.at(-1).snapshot, 'start')
  assert.deepEqual(closed, ['test-token'])
})
