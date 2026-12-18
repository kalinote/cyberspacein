import test from 'node:test'
import assert from 'node:assert/strict'
import { groupRuns, summarize } from '../src/views/studio/metrics.js'

const config = { 'tags:a': { tags: ['研究','自动'] }, 'price:m': { input: 2, output: 4, cached: 1 } }
const call = { _id: { model:'m', child:'' }, calls:1, metered:1, tools:2, input:100, cached:40, output:20, first:'2026-01-01T00:00:04' }
const run = { _id:'r', agent_id:'a', agent:'分析', session_id:'s', created_at:'2026-01-01T00:00:01',
  queued_at:'2026-01-01T00:00:01', started_at:'2026-01-01T00:00:03', finished_at:'2026-01-01T00:00:06',
  status:'completed', groups:[call,{...call,_id:{model:'m',child:'sub:s:1'}}] }

test('子任务累计一次，缓存折价，首字耗时按开始时间计算',()=>{
  const result=summarize([run],config)
  assert.equal(result.runs,1)
  assert.equal(result.children,1)
  assert.equal(result.sessions,1)
  assert.equal(result.calls,2)
  assert.equal(result.cost,'0.00048')
  assert.equal(result.first,'1.00 秒')
  assert.equal(result.wait,'2.00 秒')
  assert.equal(result.p95,'3.00 秒')
})

test('标签允许交叉、按模型拆分不重复计费，行动无会话时不虚增会话数',()=>{
  const row={...run,session_id:null,groups:[call,{...call,_id:{model:'new',child:''}}]}
  const groups=groupRuns([row],'model',config)
  assert.equal(groups.length,2)
  assert.equal(groups.reduce((n,g)=>n+g.calls,0),2)
  assert.equal(groups.reduce((n,g)=>n+g.unknown,0),1)
  assert.equal(groupRuns([row],'tags',config).length,2)
  assert.equal(summarize([row],config).sessions,0)
})

test('排队中的任务不稀释成功率，未知耗时不写成零',()=>{
  const row={...run,_id:'q',status:'queued',started_at:null,finished_at:null,groups:[]}
  assert.equal(summarize([run,row],config).success,'100.0%')
  assert.equal(summarize([row],config).avg,'—')
})

test('区分运行完成和业务达成，去重运行及费用，排除未评定的旧结果', () => {
  const row = { ...run, task_outcome: 'needs_review', waiting_seconds: 1 }
  const result = summarize([row, row,
    { ...run, _id: 'legacy', task_outcome: 'legacy', groups: [] },
    { ...run, _id: 'waiting', status: 'awaiting_approval', finished_at: null, groups: [] },
    { ...run, _id: 'ok', task_outcome: 'succeeded', groups: [] },
  ], config)
  assert.equal(result.runs, 4)
  assert.equal(result.calls, 2)
  assert.equal(result.ended, 3)
  assert.equal(result.success, '100.0%')
  assert.equal(result.assessed, 2)
  assert.equal(result.achievement, '50.0%')
  assert.equal(result.needsReview, 1)
  assert.equal(result.awaiting, 1)
  assert.equal(result.avg, '2.67 秒')
})
