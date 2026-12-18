/** 浏览器验收读取构建产物。所有页面资源和请求均在本进程内响应，禁止转发真实接口。 */
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { existsSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { join } from 'node:path'

const { chromium } = createRequire(import.meta.url)('playwright')
const dist = fileURLToPath(new URL('../../dist/', import.meta.url))
const base = 'http://analysis.test'
const output = process.env.ANALYSIS_UI_DIR
const time = '2026-12-18T10:00:00'
const task = {
  _id: 'task-1', title: '核实港口开放日的日期变化', goal: '核实活动日期及报名要求，区分已确认事项与待核实信息。',
  scope: '以本月两份公开通知为限', expected: '列出日期、依据和待确认事项',
  workspace_id: 'ws-1', owner_user_id: 'test', agent_id: 'agent-1', progress: 'submitted',
  source: { kind: 'entity', entity_type: 'article', id: 'source-1', version: '6:1' }, updated_at: time,
}
const run = {
  _id: 'run-1', session_id: 'session-1', generation: 1, status: 'completed', created_at: time, finished_at: time,
  agent_id: task.agent_id, result: { task_outcome: 'succeeded' }, budget: { used: { tokens: 231 }, limits: { tokens: 4000 } },
  snapshot: { model: '隔离评测模型', sha256: '12'.repeat(32) }, source: task.source,
}
const citation = { kind: 'article', id: 'source-1', version: '6:1', field: 'clean_content', offset: 8, quote: '开放日改至十二月二十日举行。' }
const fact = {
  id: 'F1', kind: 'fact', text: '本次开放日调整至十二月二十日。', evidence: [citation],
  counterevidence: [{ ...citation, id: 'source-2', version: '1:1', quote: '原定十二月十九日开放。' }],
  reasoning: '新通知明确替代了先前安排。', verification: '逐字比对两份通知的日期与发布时间。',
}
const hypothesis = { id: 'H1', kind: 'hypothesis', text: '原有预约可能继续有效。', gap: '通知未说明旧预约是否有效。', next_action: '查阅报名须知。', evidence: [], counterevidence: [] }

function makeReport(revision, status) {
  return {
    _id: 'report-' + revision, revision, status, task_id: task._id, title: task.title, created_at: time, run_id: run._id,
    session_id: run.session_id, reviews: [], checks: [], transfers: [],
    payload: {
      summary: revision === 2 ? '开放日延后一天。原有预约是否有效仍待确认。' : '活动日期仍待确认。',
      conclusions: revision === 2 ? [fact, hypothesis] : [hypothesis],
      uncertainties: ['旧预约处理方式'], recommendations: ['核对正式报名说明'], artifact_ids: ['file-1'], operation_ids: [],
    },
  }
}

function sessionEvents(approval, after, before) {
  const lines = []
  for (const [seq, type, payload] of before ? [
    [1, 'user_message', { content: '较早问题' }], [2, 'approval_required', { ...approval, resolution: null }],
  ] : [
    [3, 'approval_required', { ...approval, resolution: 'approved' }],
    [4, 'status', { status: 'running' }], [5, 'stream', { delta: '实测正文' }],
    [6, 'stream_end', {}], [7, 'result', { status: 'completed', result: { success: true, task_outcome: 'succeeded', user_markdown: '实测正文' } }],
  ]) {
    if (seq > after) lines.push('id: ' + seq, 'event: ' + type, 'data: ' + JSON.stringify({ ...payload, run_id: 'run-1' }), '', '')
  }
  lines.push('event: replay_end', 'data: ' + JSON.stringify({ through_seq: 7, first_seq: before ? 1 : 3, has_older: !after && !before }), '', '')
  return lines.join('\n')
}

async function visit(browser, mobile) {
  const name = mobile ? '手机' : '桌面'
  const context = await browser.newContext({
    viewport: mobile ? { width: 390, height: 844 } : { width: 1440, height: 1000 },
    isMobile: mobile, hasTouch: mobile, deviceScaleFactor: 1, locale: 'zh-CN', serviceWorkers: 'block',
  })
  const page = await context.newPage()
  page.setDefaultTimeout(8000)
  const requests = []
  const errors = []
  const reports = [makeReport(2, 'submitted'), makeReport(1, 'returned')]
  let readOnly = false
  let restricted = false
  let waiting = false
  const approval = { approval_request_id: 'req-1', run_id: 'run-1', source: 'tool:验收', payload: { reason: '核对待审批项' } }
  const headers = {
    'access-control-allow-origin': base, 'access-control-allow-methods': 'GET,POST,PUT,OPTIONS',
    'access-control-allow-headers': 'authorization,content-type,last-event-id,x-safe-mode',
    'access-control-expose-headers': 'X-Analysis-Cursor',
  }
  page.on('pageerror', error => errors.push({ url: page.url(), message: error.message, stack: error.stack }))
  page.on('console', event => {
    if (event.type() === 'warning') console.warn(event.text().slice(0, 300))
  })
  await page.addInitScript(() => {
    addEventListener('unhandledrejection', event => console.warn('未捕获的异步异常', event.reason?.target?.src || event.reason?.message))
    localStorage.setItem('csi_auth_v2', JSON.stringify({ accessToken: 'isolated-browser-test', user: { uuid: 'test' }, sessionId: 'test' }))
    localStorage.setItem('csi_agent_auto_approve', 'true')
  })
  await context.route('**/*', async route => {
    const request = route.request()
    const url = new URL(request.url())
    if (request.method() === 'OPTIONS') return route.fulfill({ status: 204, headers })
    if (url.pathname.startsWith('/api/v1/')) {
      const path = url.pathname.slice(7)
      const json = data => route.fulfill({ headers, json: { code: 0, data } })
      const body = request.postDataJSON()
      requests.push({ path, body, params: url.searchParams, headers: request.headers() })
      if (path === '/auth/me') return json({
        user: { uuid: 'test', username: '隔离验收' }, authorization_version: readOnly ? 2 : 1, session_id: 'test',
        permissions: readOnly ? ['page:agent:analysis:access', 'operation:agent:session:read', 'operation:agent:report:read'] : ['*'],
      })
      const material = path.match(/^\/(article|forum)\/detail\/([a-z0-9-]+)$/)
      if (material) return json({
        uuid: material[2], entity_type: material[1], title: '开放日材料', clean_content: '开放日改至十二月二十日举行。',
        author_name: '筹备处', platform: '隔离资料库', source_id: 'old-id', keywords: [], entities: {}, tags: [],
        publish_at: time, crawled_at: time, images: [], attachments: [],
      })
      if (path === '/agent/reports') return json({ items: [reports[0]], total: 1 })
      if (path === '/agent/runs/run-1') return json({ run_id: 'run-1', receipts: [
        { tool_name: 'wiki_edit', status: 'succeeded', outcome: 'success', revision: 7, operation_id: 'op-2', reconciled_at: time },
      ] })
      if (path === '/agent/tasks') return json({ items: [task], total: 1 })
      if (path === '/agent/tasks/task-1') return json({ task, runs: [run], reports, more_runs: false, more_reports: false })
      if (path === '/agent/reports/report-2/review') {
        reports[0].status = 'published'
        reports[0].reviews = [{ ...body, id: 'decision-1', actor: 'test', at: time }]
        return json({ report_id: 'report-2', revision: 2, status: 'published' })
      }
      if (path.startsWith('/agent/reports/')) return json(restricted
        ? { _id: 'report-2', restricted: true, status: 'published', revision: 2,
            checks: [{ conclusion_id: 'F1', code: 'deleted', message: '来源已删除或不存在' }] } : reports.find(row => path.endsWith(row._id)))
      if (path === '/agent/artifacts/file-1') return json({ content: '经授权的附件文本', sha256: 'ab'.repeat(32), offset: 0, next_offset: null })
      if (path === '/agent/agents-list') return json([{ id: 'agent-1', name: '隔离引擎', workspace_id: 'ws-1' }])
      if (path === '/agent/start') return json({ agent_id: 'agent-1', session_id: 'session-1', run_id: 'run-1', task_id: 'task-1' })
      if (path === '/agent/sessions/session-1') return json({
        id: 'session-1', agent_id: 'agent-1', agent_name: '隔离引擎', workspace_id: 'ws-1', status: waiting ? 'awaiting_approval' : 'completed',
        active_run_id: waiting ? 'run-1' : null, last_run_id: 'run-1', pending_approval: waiting ? approval : null, task_id: 'task-1',
      })
      if (path === '/agent/status') {
        const after = Number(request.headers()['last-event-id'] || 0)
        const body = waiting ? [
          'event: snapshot', 'data: ' + JSON.stringify({ through_seq: 8, status: 'awaiting_approval', run_id: 'run-1', pending_approval: approval, expired: true }),
          '', 'event: replay_end', 'data: {"through_seq":8,"first_seq":null,"has_older":false}', '', '',
        ].join('\n') : sessionEvents(approval, after, url.searchParams.get('before_seq'))
        return route.fulfill({ headers: { ...headers, 'x-analysis-cursor': '1' }, contentType: 'text/event-stream', body })
      }
      if (path === '/studio/targets') return json({
        items: [{ _id: 'target-1', name: '滨海活动', type: '事件', priority: '普通', tags: [], status: '跟踪中', deleted: false, rules: [], attributes: {} }],
        links: [], events: [], activity: [], types: {},
      })
      if (path === '/agent/knowledge') return json([{ report_id: 'report-2', revision: 2, text: fact.text, id: fact.id }])
      if (request.method() !== 'GET') errors.push('意外写入 ' + path)
      return json([])
    }
    if (url.origin !== base) return route.abort()
    if (/^\/(?:assets|brand)\/[\w.-]+$/.test(url.pathname) && existsSync(join(dist, url.pathname))) {
      return route.fulfill({ path: join(dist, url.pathname) })
    }
    if (request.resourceType() === 'document') return route.fulfill({ path: join(dist, 'index.html') })
    return route.abort()
  })
  const button = text => page.getByRole('button', { name: text, exact: true })
  const capture = async suffix => {
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)
    assert.ok(overflow <= 1, name + suffix + ' 页面横向溢出 ' + overflow)
    if (output) await page.screenshot({ path: join(output, 'analysis-' + (mobile ? 'mobile' : 'desktop') + '-' + suffix + '.png'), animations: 'disabled' })
  }
  try {
    await page.goto(base + '/agent/tasks')
    await page.getByText(task.title, { exact: true }).click()
    await page.getByText('调查报告 · 第 2 版').waitFor()
    assert.ok(await button('确认发布').isDisabled())
    await capture('review')
    const note = page.getByRole('textbox', { name: '审核意见' })
    await note.fill('本轮逐条核实')
    await page.locator('.conclusion button').first().click()
    await page.getByText(citation.quote, { exact: true }).waitFor()
    if (mobile) {
      await capture('evidence')
      await button('返回报告').click()
      await page.getByText(citation.quote, { exact: true }).waitFor({ state: 'hidden' })
    }
    assert.equal(await note.inputValue(), '本轮逐条核实')
    await page.getByText('比较其他版本', { exact: true }).click()
    await page.locator('article .el-select').click()
    await page.getByText('对照第 1 版', { exact: true }).last().click()
    await page.getByText(/1 条结论变化/).waitFor()
    await page.getByText('已核对原文及反证，确认此事实', { exact: true }).click()
    assert.ok(await button('确认发布').isEnabled())
    await button('确认发布').click()
    await page.getByText('已发布', { exact: true }).first().waitFor()
    const reviews = requests.filter(item => item.path.endsWith('/review'))
    assert.equal(reviews.length, 1)
    assert.deepEqual(reviews[0].body, { action: 'publish', expected_revision: 2, confirmed_facts: ['F1'], note: '本轮逐条核实' })
    await page.getByText(/阅读附件/).click()
    await page.getByText('经授权的附件文本', { exact: true }).waitFor()
    assert.equal(requests.find(row => row.path.includes('/artifacts/')).params.get('run_id'), run._id)
    await page.keyboard.press('Escape')
    await page.getByText('经授权的附件文本').waitFor({ state: 'hidden' })
    await page.goto(base + '/agent/analysis/session-1?agent_id=agent-1')
    await page.getByText('实测正文', { exact: true }).first().waitFor()
    assert.equal(await page.getByText('实测正文', { exact: true }).count(), 1)
    assert.equal(await button('批准').count(), 0)
    if (await button('加载更早事件').isVisible()) await button('加载更早事件').click()
    await page.getByText('较早问题', { exact: true }).waitFor()
    const history = requests.find(row => row.params.has('before_seq'))
    assert.equal(history.params.get('through_seq'), '7')
    assert.equal(history.params.get('before_seq'), '3')
    if (!requests.some(req => req.headers['last-event-id'] === '7')) {
      await page.waitForRequest(req => req.headers()['last-event-id'] === '7', { timeout: 4500 })
    }
    assert.equal(await page.getByText('实测正文', { exact: true }).count(), 1)
    await capture('session')
    if (mobile) await button('资料').click()
    await page.getByText('查看操作记录', { exact: true }).first().click()
    await page.getByText('已通过业务记录核实', { exact: true }).waitFor()
    const receipt = requests.find(row => row.path === '/agent/runs/run-1')
    assert.equal(receipt.params.get('include_receipts'), 'true')
    assert.equal(receipt.params.get('session_id'), 'session-1')
    console.log(name + '报告、引用、审核、附件、旧会话、历史翻页与游标重连通过')
    await page.goto(base + '/studio/targets?target=target-1')
    await button('发起目标调查').click()
    const dialog = page.getByRole('dialog', { name: '运行分析引擎' })
    await dialog.waitFor()
    assert.equal(await dialog.getByPlaceholder('用于查找任务和区分报告版本').inputValue(), '滨海活动')
    await dialog.getByPlaceholder('需要核实的核心问题').fill('核实日期')
    await dialog.getByPlaceholder('时间区间、可用来源和排除项').fill('审核过的资料')
    await dialog.getByPlaceholder('交付内容和判断完成的标准').fill('分列证据及反证')
    if (!mobile) await dialog.locator('.monaco-editor').first().waitFor()
    await capture('start')
    await button('确定运行').click()
    await page.getByText('调查报告 · 第 2 版').waitFor()
    const start = requests.find(item => item.path === '/agent/start').body
    assert.equal(start.mode, 'formal')
    assert.equal(start.auto_approve, false)
    assert.equal(start.task.source_kind, 'target')
    assert.equal(start.task.source_ref.id, 'target-1')
    assert.ok(start.request_id)
    const ids = new Set([start.request_id])
    for (const kind of ['article', 'forum']) {
      const uuid = kind === 'article' ? 'a'.repeat(32) : 'f'.repeat(32)
      await page.goto(base + '/details/' + kind + '/' + uuid)
      if (!mobile) {
        await button('查看引用此材料的调查报告').click()
        await page.getByText(task.title, { exact: true }).first().waitFor()
        const ref = requests.findLast(item => item.path === '/agent/reports')
        assert.equal(ref.params.get('kind'), kind)
        assert.equal(ref.params.get('source_id'), uuid)
      }
      await button(mobile ? '发起分析' : '分析此实体').click()
      await dialog.getByText('正式调查', { exact: true }).click()
      await dialog.getByText('关联来源 · ' + uuid, { exact: true }).waitFor()
      await dialog.getByPlaceholder('用于查找任务和区分报告版本').fill('开放日资料核对')
      await dialog.getByPlaceholder('需要核实的核心问题').fill('核实开放日时间')
      await dialog.getByPlaceholder('时间区间、可用来源和排除项').fill('本月公开资料')
      await dialog.getByPlaceholder('交付内容和判断完成的标准').fill('核对开放日变更记录')
      await button('确定运行').click()
      await page.waitForURL(url => url.searchParams.get('agent_session') === 'session-1')
      const payload = requests.findLast(item => item.path === '/agent/start').body
      assert.equal(payload.mode, 'formal')
      assert.equal(payload.task.source_kind, 'entity')
      assert.deepEqual(payload.task.source_ref, { id: uuid, entity_type: kind })
      assert.ok(payload.request_id && !ids.has(payload.request_id))
      ids.add(payload.request_id)
      await page.getByText('实测正文', { exact: true }).first().waitFor()
      await capture(kind)
      await page.getByRole('link', { name: '查看调查与报告', exact: true }).first().click()
      await page.getByText('调查报告 · 第 2 版').waitFor()
    }
    console.log(name + '操作对账、文章和论坛发起、嵌入面板与报告跳转通过')
    readOnly = true
    await page.goto(base + '/agent/tasks/task-1')
    await page.getByText('调查报告 · 第 2 版').waitFor()
    assert.equal(await button('重新调查').count(), 0)
    assert.equal(await button('确认发布').count(), 0)
    assert.equal(await page.getByText('选入知识变更').count(), 0)
    restricted = true
    await button('刷新').click()
    await page.getByText(/部分来源已受限/).waitFor()
    await page.getByText('结论 F1 · 来源已删除或不存在').waitFor()
    assert.equal(await page.getByText(citation.quote).count(), 0)
    assert.equal(await page.getByText(/阅读附件/).count(), 0)
    await capture('source-restricted')
    waiting = true
    await page.goto(base + '/agent/analysis/session-1')
    await page.getByText(/当前账号没有执行审批的权限/).waitFor()
    assert.equal(await button('批准').count(), 0)
    await capture('restricted')
    await button('关闭').last().click()
    assert.deepEqual(errors, [])
    console.log(name + '目标调查、自动执行隔离、权限收窄和过期快照通过')
  } catch (error) {
    console.error(name, page.url(), errors, (await page.locator('body').innerText()).slice(-950))
    if (output) await page.screenshot({ path: join(output, 'analysis-ui-failed-' + name + '.png') })
    throw error
  } finally {
    await context.close()
  }
}

const browser = await chromium.launch({ headless: true, channel: 'chrome' })
try {
  await visit(browser, false)
  await visit(browser, true)
} finally {
  await browser.close()
}
