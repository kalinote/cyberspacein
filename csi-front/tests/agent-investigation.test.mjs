import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { ref, computed, toValue, watch, nextTick } from 'vue'
import * as events from '../src/utils/agentSse.js'
import * as status from '../src/utils/agent/sessionStatus.js'
import * as approval from '../src/utils/agentApproval.js'
import { PERM } from '../src/utils/permissions.js'
import {
  analysisRequest, budgetValues, compareConclusions, investigationSourceLink, taskLink,
} from '../src/utils/agent/investigation.js'
import { summarize } from '../src/views/studio/metrics.js'

function load(path, bindings, names) {
  const source = readFileSync(new URL('../src/' + path, import.meta.url), 'utf8')
    .replace(/^import[\s\S]*?from ['"][^'"]+['"]\r?\n/gm, '')
    .replace(/^export /gm, '')
  return new Function(...Object.keys(bindings), source + '\nreturn {' + names + '}')(...Object.values(bindings))
}

function client(fetch) {
  return load('utils/agentSseClient.js', {
    fetch, getAuthState: () => ({ accessToken: 'test' }), safeMode: ref(true),
    handleApiAuthorizationFailure: ({ code }) => code === 240300 ? 'forbidden' : 'other',
  }, 'AgentSseError, openAuthenticatedSse')
}

test('同一请求超时后重试沿用编号，任务或参数变化不得重复使用', () => {
  const task = { agent_id: 'a', task_id: 't', previous_run_id: 'r', mode: 'formal', budget_limits: { seconds: 30 } }
  const first = analysisRequest(task)
  assert.match(first.data.request_id, /^[a-f0-9]{32}$/)
  assert.equal(analysisRequest(structuredClone(task), first), first)
  assert.notEqual(analysisRequest({ ...task, task_id: 'other' }, first).data.request_id, first.data.request_id)
  assert.notEqual(analysisRequest(task).data.request_id, first.data.request_id)
  assert.deepEqual(budgetValues({ seconds: 5, tokens: 0, tool_calls: -2, cost_micros: 3.1, failures: null }), { seconds: 5 })
})

test('来源跳转限定为系统路由，报告对照保留增加、变更与删除', () => {
  assert.equal(investigationSourceLink({ kind: 'entity', entity_type: 'forum', id: 'a/b' }), '/details/forum/a%2Fb')
  assert.equal(investigationSourceLink({ kind: 'target', id: 'x#y' }), '/studio/targets?target=x%23y')
  assert.equal(investigationSourceLink({ kind: 'external', id: 'https://other.test' }), '')
  assert.deepEqual(taskLink('x', 'rev'), { name: 'Investigation', params: { taskId: 'x' }, query: { report: 'rev' } })
  const changes = compareConclusions([{ id: 'F1', text: '二' }, { id: 'H2' }], [{ id: 'F1', text: '一' }, { id: 'H1' }])
  assert.deepEqual(changes.map(c => c.change), ['变更', '新增', '移除'])
  assert.equal(changes[0].before.text, '一')
})

test('新游标协议拒绝确认只有半段的事件，兼容无游标标记的旧接口', async () => {
  for (const cursor of [true, false]) {
    const headers = { 'Content-Type': 'text/event-stream' }
    if (cursor) headers['X-Analysis-Cursor'] = '1'
    const lines = 'id: 6\r\nevent: stream\r\ndata: {"delta":"回答"}\r\n\r\nid: 7\nevent: result\ndata: {"result"'
    const { openAuthenticatedSse } = client(async (_, req) => {
      assert.equal(req.headers['Last-Event-ID'], '5')
      assert.equal(req.headers['X-Safe-Mode'], '1')
      assert.equal(req.headers.Authorization, 'Bearer test')
      return new Response(new ReadableStream({ start(controller) {
        for (const byte of new TextEncoder().encode(lines)) controller.enqueue(Uint8Array.of(byte))
        controller.close()
      } }), { headers })
    })
    const received = []
    await openAuthenticatedSse('test', { afterSeq: 5, onOpen: meta => assert.equal(meta.cursor, cursor),
      onEvent: event => received.push(event) })
    assert.deepEqual(received[0], { type: 'stream', lastEventId: '6', data: '{"delta":"回答"}' })
    assert.equal(received.length, cursor ? 1 : 2)
  }
})

test('旧页连接缺少边界、被撤权或超出队列容量时禁止拼接半页', async () => {
  for (const type of ['access_revoked', 'resync', 'stream', 'replay_end']) {
    const { fetchReplayBatch } = load('utils/agentSseReplay.js', {
      openAuthenticatedSse: async (_, opts) => {
        opts.onEvent({ type: 'status', data: '{}', lastEventId: '2' })
        opts.onEvent({ type, data: '{"first_seq":2}' })
      },
    }, 'fetchReplayBatch')
    const result = fetchReplayBatch('/agent/status?before_seq=3&through_seq=7', { expectedLimit: 10 })
    if (type === 'replay_end') assert.equal((await result).boundary.first_seq, 2)
    else if (type === 'access_revoked') await assert.rejects(result, { kind: 'forbidden' })
    else await assert.rejects(result, /历史事件/)
  }
})

test('历史接缝合并跨页正文及同一审批，不重开旧审批', () => {
  const older = [{ kind: 'approval_required', payload: { approval_request_id: 'q' } },
    { kind: 'assistant_stream', text: '前半', streaming: true }]
  const now = [{ kind: 'assistant_stream', text: '后半', streaming: false },
    { kind: 'approval_required', payload: { approval_request_id: 'q', resolution: 'approved' } }]
  const timeline = events.prependAgentHistory(older, now)
  assert.equal(timeline.length, 2)
  assert.equal(timeline[0].text, '前半后半')
  assert.equal(timeline[1].payload.resolution, 'approved')
})

function session(bindings = {}) {
  const { useAgentSessionStream } = load('composables/useAgentSessionStream.js', {
    ref, computed, toValue, watch, nextTick, onUnmounted: () => {}, analysisRequest,
    ...events, ...status, ...approval, PERM, hasPerm: () => true, getAuthState: () => ({}), safeMode: ref(false),
    ElMessage: { error() {}, success() {} }, ...bindings,
  }, 'useAgentSessionStream')
  return useAgentSessionStream({ sessionId: ref('s'), agentId: 'a' })
}

test('过期快照恢复活动代次，重复片段不再显示，翻页撤权清空会话与对话框', async () => {
  let send
  const stream = session({
    agentApi: { getAgentStatusUrl: () => 'test' },
    openAuthenticatedSse: (_, { onOpen, onEvent, signal }) => new Promise(resolve => {
      send = (type, data, id) => onEvent({ type, data: JSON.stringify(data), lastEventId: id })
      onOpen({ cursor: true })
      signal.addEventListener('abort', () => resolve())
    }),
    fetchReplayBatch: async () => { throw Object.assign(new Error('撤销访问'), { kind: 'forbidden' }) },
  })
  stream.connectSSE()
  send('snapshot', { status: 'awaiting_approval', run_id: 'r', through_seq: 8, expired: true,
    pending_approval: { run_id: 'r', approval_request_id: 'q', source: 'tool:wiki_edit' } })
  assert.equal(stream.showApprovalDialog.value, false)
  send('replay_end', { through_seq: 8, has_older: true, first_seq: 7 })
  assert.equal(stream.session.value.active_run_id, 'r')
  assert.ok(stream.showApprovalDialog.value)
  send('stream', { delta: '新正文' }, '9')
  send('stream', { delta: '新正文' }, '9')
  assert.equal(stream.timelineItems.value.at(-1).text, '新正文')
  await stream.loadOlderEvents()
  assert.equal(stream.session.value, null)
  assert.equal(stream.showApprovalDialog.value, false)
  assert.deepEqual(stream.timelineItems.value, [])
  assert.match(stream.sseError.value, /权限已失效/)
})

test('暂停和恢复只针对页面所见的运行，权限收窄后不再提交', async () => {
  const granted = ref(true)
  const actions = []
  const stream = session({
    hasPerm: () => granted.value,
    agentApi: {
      resumeAgent: async payload => { actions.push(payload); return { code: 0 } },
      getAgentSessionDetail: async () => ({ code: 0, data: { id: 's', active_run_id: 'r', status: 'running' } }),
    },
  })
  stream.session.value = { status: 'paused', active_run_id: 'r' }
  stream.sessionRuntimeStatus.value = 'paused'
  await stream.cancel('pause')
  assert.equal(actions.length, 0)
  await stream.cancel('resume')
  assert.deepEqual(actions, [{ agent_id: 'a', session_id: 's', run_id: 'r' }])
  granted.value = false
  assert.equal(stream.canCancel.value, false)
  stream.sessionRuntimeStatus.value = 'paused'
  assert.equal(stream.canResume.value, false)
})

test('多次审批后使用累计排队时间，挂起和再次排队不计执行耗时', () => {
  const at = second => new Date(second * 1000).toISOString()
  const stats = summarize([{ _id: 'r', groups: [], status: 'completed', created_at: at(0), started_at: at(1),
    queued_at: at(90), waiting_seconds: 80, queue_seconds: 4, finished_at: at(100) }], {})
  assert.equal(stats.avg, '16.00 秒')
  assert.equal(stats.wait, '4.00 秒')
})
