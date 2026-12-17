import test from 'node:test'
import assert from 'node:assert/strict'
import { trialIssues, sampleResources, articleComparison, draftProblem, requestEstimate, siteRequests, releases, runStage, sampleData } from '../src/utils/runtimeCenter.js'

test('按发布指针识别历史版本、候选版本与依赖变化', () => {
  const old = { manifest:{ name:'demo', dependencies:{ sdk:'1' } }, release:{sha256:'old'}, tested:{} }
  const current = { ...old, manifest:{ name:'demo', dependencies:{ sdk:'2' } }, release:{sha256:'current'} }
  const [a,b,c] = releases({
    versions:{demo:{'1.0.0':old, '1.1.0':current, '1.2.0':{ ...old, tested:null }}},
    published:[{ _id:'demo', mode:'activate', release:{ version:'1.1.0', sha256:'current' }, versions:{'1_0_0':old} }]
  })
  assert.equal(a.rollback, true)
  assert.deepEqual(a.changes.map(item => item.key), ['dependencies'])
  assert.equal(b.active, true)
  assert.equal(c.status, '未试跑')
})

test('只有旧入口已登记的站点才提供切回操作', () => {
  const versions = { collector_demo:{ '1.0.0':{ manifest:{ type:'collector', id:'demo' }, release:{} } } }
  assert.equal(releases({ versions })[0].canFallback, false)
  assert.equal(releases({ versions, legacy_collectors:['other'] })[0].canFallback, false)
  assert.equal(releases({ versions, legacy_collectors:['demo'] })[0].canFallback, true)
  const onlyLocal = releases({
    versions: { ...versions, ordinary: { '1.0.0': { manifest: { type: 'component' }, release: {} } } },
    crawlab_enabled: false, legacy_collectors: ['demo']
  })
  assert.deepEqual(onlyLocal.map(row => row.canFallback), [false, false])
})

test('区分上游、容量、启动失败与租约失效', () => {
  assert.equal(runStage({status:'pending'},true),'等待上游')
  assert.equal(runStage({status:'dispatched',execution_backend:'local'}),'等待容量')
  assert.equal(runStage({status:'failed'}),'启动失败')
  assert.equal(runStage({status:'running',lease_expires_at:'2020-01-01'}),'心跳过期')
  assert.equal(runStage({status:'succeeded',lease_expires_at:'2020-01-01'}),'已完成')
})

test('审核样本不允许连接队列', () => {
  assert.throws(() => sampleData('{"outputs":{"a":{}}}'))
  assert.throws(() => sampleData('{"inputs":{"k":{"type":"reference"}}}'))
  assert.deepEqual(sampleData('{"config":{}}'), {config:{}})
})

test('采集器规则草稿按设备步骤校验，不允许带凭据的栏目地址', () => {
  const data = { site:'daily', name:'日报', section:'资讯', version:'1.0.0', start:'https://example.org/news', listing:'', detail:'', authorized:false }
  assert.equal(draftProblem(data,0),'')
  assert.match(draftProblem(data,1),/列表页/)
  data.listing = '<a href="/1">文章</a>'
  assert.equal(draftProblem(data,1),'')
  assert.match(draftProblem(data),/详情页/)
  assert.match(draftProblem(data, 2, true), /第二页/)
  data.second_listing = '<a href="/2">文章</a>'
  assert.equal(draftProblem(data, 2, true), '')
  assert.match(draftProblem(data, 3, true), /详情页/)
  data.detail = '<article><h1>标题</h1>正文</article>'
  assert.match(draftProblem(data),/授权/)
  data.authorized = true
  assert.equal(draftProblem(data),'')
  for (const start of ['http://example.org', 'https://user@example.org', 'https://example.org/?key=123']) {
    assert.match(draftProblem({ ...data, start }),/HTTPS/)
  }
})

test('JSON 接口模板逐页校验响应并独立确认授权', () => {
  const data = { template:'json_feed', site:'feed', name:'文章', section:'资讯', version:'1.0.0', start:'https://example.org/feed', listing:'', second_listing:'', authorized:false }
  assert.equal(draftProblem(data, 0, true), '')
  assert.match(draftProblem(data, 1, true), /首页 JSON/)
  data.listing = '{"items":[]}'
  assert.equal(draftProblem(data, 1, true), '')
  assert.match(draftProblem(data, 2, true), /第二页 JSON/)
  data.second_listing = '{"items":[]}'
  assert.match(draftProblem(data, 3, true), /授权/)
  data.authorized = true
  assert.equal(draftProblem(data, 3, true), '')
  assert.equal(draftProblem(data), '')
})

test('JSON 全量对照显示核对范围，阻止缺页、格式错误和空预期', () => {
  const pages = ['https://example.org/feed','https://example.org/page2']
  const articles = { 'https://example.org/a':{ title:'标题', contains:'正文' }, 'https://example.org/b':{} }
  const config = { article_expectations:{ pages, articles }, samples:{ feed:{ [pages[0]]:'[]' } } }
  assert.match(articleComparison(JSON.stringify({config}), 'feed', 2).error, /第 2 页/)
  config.samples.feed[pages[1]] = '['
  assert.match(articleComparison(JSON.stringify({config}), 'feed', 2).error, /有效的 JSON/)
  config.samples.feed[pages[1]] = '[]'
  assert.deepEqual(articleComparison(JSON.stringify({config}), 'feed', 2), { pages:2, articles:2, titles:1, bodies:1 })
  config.article_expectations.articles = {}
  assert.match(articleComparison(JSON.stringify({config}), 'feed', 2).error, /文章/)
  assert.match(articleComparison('{}', 'feed', 2).error, /pages/)
})

test('组合模板逐页校验 JSON 和 HTML，核对每个详情地址', () => {
  const page = 'https://example.org/api'
  const detail = 'https://example.org/story'
  const data = { template:'json_html', site:'mix', name:'组合', section:'新闻', version:'1.0.0', start:page, listing:'[]', second_listing:'[]', authorized:true }
  assert.equal(draftProblem(data, 2, true), '')
  assert.match(draftProblem(data, 3, true), /详情页/)
  data.detail = '<article>样本</article>'
  assert.equal(draftProblem(data, 3, true), '')
  data.listing = '<html>'
  assert.match(draftProblem(data, 2), /首页 JSON/)
  const config = { article_expectations:{ pages:[page], articles:{ [detail]:{} } }, samples:{ mix:{ [page]:'[]' } } }
  assert.match(articleComparison(JSON.stringify({config}), 'mix', 1, true).error, /独立的 HTML/)
  config.samples.mix[detail] = data.detail
  assert.equal(articleComparison(JSON.stringify({config}), 'mix', 1, true).articles, 1)
})

test('JSON 显式分页校验起始值、条数和首页游标，允许零值', () => {
  const data = { template:'json_feed', site:'daily', name:'日报', section:'新闻', version:'1.0.0',
    start:'https://example.org/news', listing:'{"meta":{"next":0}}', second_listing:'[]', authorized:true }
  const page = { mode:'page', param:'p', start:0 }
  const offset = { ...page, mode:'offset', size_param:'limit', size:10 }
  const cursor = { mode:'cursor', param:'after', cursor_path:'meta.next' }
  for (const pagination of [page, offset, cursor]) {
    assert.equal(draftProblem({ ...data, pagination }, 3, true), '')
  }
  for (const pagination of [{ ...page, start:-1 }, { ...page, param:'api_key' }, { ...offset, size:0 },
    { ...offset, size_param:'P' }, { ...cursor, cursor_path:'meta..next' }]) {
    assert.ok(draftProblem({ ...data, pagination }, 0, true))
  }
  assert.match(draftProblem({ ...data, pagination:cursor, listing:'{}' }, 1, true), /首页缺少/)
})

test('按列表和独立详情估算预算，纯接口不额外计算详情', () => {
  const data = { template:'json_html', policy:{ max_pages:40, request_budget:2000 }, pagination:{ size:50 } }
  assert.deepEqual(requestEstimate(data), { total:2040, details:2000, over:true, fullPages:39, unknown:false })
  assert.equal(requestEstimate({ ...data, template:'json_feed' }).total, 40)
  delete data.pagination
  assert.equal(requestEstimate(data).unknown, true)
  data.listing = '{"data":{"rows":[{},{}]}}'
  assert.equal(requestEstimate(data).total, 120)
})

test('校验预算、布尔停止条件和审核样本请求数', () => {
  const policy = { max_pages:2, request_budget:3, stop:'is_end', flag_path:'meta.done' }
  const data = { template:'json_feed', site:'daily', name:'日报', section:'新闻', version:'1.0.0',
    start:'https://example.org/news', listing:'{"meta":{"done":false}}', second_listing:'{"meta":{"done":true}}', authorized:true, policy }
  assert.equal(draftProblem(data, 3, true), '')
  assert.match(draftProblem({ ...data, listing:data.second_listing }, 1, true), /首页结束/)
  assert.match(draftProblem({ ...data, second_listing:'{}' }, 2, true), /布尔值/)
  for (const invalid of [{ max_pages:101 }, { request_budget:2001 }, { stop:'short', short_size:0 }]) {
    assert.ok(draftProblem({ ...data, policy:{ ...policy, ...invalid } }, 0, true))
  }
  const text = JSON.stringify({ config:{ samples:{ daily:{ a:'[]', b:'[]', c:'正文', d:'正文' } },
    article_expectations:{ pages:['a','b'], articles:{ c:{}, d:{} } } } })
  assert.match(articleComparison(text, 'daily', 2, true, policy).error, /请求预算/)
  assert.equal(articleComparison(text, 'daily', 2, false, policy).requests, 2)
})

test('请求统计区分重定向与初始用途，历史数据或总数异常时隐藏', () => {
  const stats = { listing:2, detail:2, media:2, auxiliary:1, redirect:1, total:8, sent:7, limit:2000, offline:false }
  assert.equal(siteRequests(stats).remaining, 1992)
  assert.equal(siteRequests(stats).rows.at(-1).count, 1)
  assert.equal(siteRequests({ ...stats, offline:true, sent:0 }).sent, 0)
  for (const invalid of [undefined, { ...stats, total:9 }, { ...stats, offline:true }, { ...stats, media:-1 }]) {
    assert.equal(siteRequests(invalid), null)
  }
})

test('样本调试优先列出缺失或异常地址，保留同路径不同参数的独立响应', () => {
  const first = 'https://example.org/api?p=1', second = 'https://example.org/api?p=2'
  const article = 'https://example.org/item'
  const text = JSON.stringify({config:{
    samples:{daily:{[first]:'[]', [second]:'[{}]', 'https://example.org/post':[{request:{}}]}},
    article_expectations:{pages:[first,second],articles:{[article]:{}}}
  }})
  const rows = sampleResources(text, 'daily', true)
  assert.equal(rows[0].missing, true)
  assert.equal(rows[0].url, article)
  assert.deepEqual(rows.map(r => r.value), ['', '[]', '[{}]'])
  assert.equal(rows[1].path, 'https://example.org/api')
  assert.deepEqual(sampleResources(text,'daily',false,[{url:'https://example.org/api'}]).map(r=>r.problem),[true,true])
  assert.deepEqual(sampleResources('{','daily',true),[])
  assert.deepEqual(sampleResources(text,'other',true),[])
})

test('复测按次数匹配相同问题，报告截断或缺失时保留不确定性', () => {
  const item = { reason:'漏采', url:'https://example.org/news' }
  const added = { ...item, reason:'标题不符' }
  const previous = { errors:2, issues:[item, item] }
  const current = { errors:2, issues:[added, item] }
  assert.deepEqual(trialIssues(previous, current), {
    remaining:[item], added:[added], absent:[item], incomplete:false
  })
  assert.equal(trialIssues(previous, undefined), null)
  assert.equal(trialIssues({ ...previous, errors:30 }, current).incomplete, true)
  assert.equal(trialIssues(previous, { errors:0, issues:[] }).absent.length, 2)
  assert.equal(previous.issues.length, 2)
})

test('两种 JSON 模板支持公开固定参数，拒绝凭据、重名和预编码值', () => {
  const data = { template:'json_feed', site:'daily', name:'日报', section:'新闻', version:'1.0.0',
    start:'https://example.org/news', listing:'[]', second_listing:'[]', authorized:true,
    pagination:{ mode:'offset', param:'offset', start:0, size_param:'limit', size:10 } }
  const channel = { name:'channel', value:'科技 +/=&100%' }
  const fixed_params = [channel, { name:'sort_by', value:'0' }]
  assert.equal(draftProblem({ ...data, fixed_params }), '')
  assert.equal(draftProblem({ ...data, template:'json_html', fixed_params }, 0, true), '')
  assert.match(draftProblem({ ...data, template:'rules', fixed_params }, 0), /JSON/)
  for (const name of ['api-key','accessKey','sessionId','api_sign','x-auth','to_ken','signature','cookie','url','auth','c&x','', 'CHANNEL', 'Limit', 'offset']) {
    assert.match(draftProblem({ ...data, fixed_params:[channel,{ name, value:'text' }] }, 0, true), /固定参数/)
  }
  for (const value of ['', '  ', '\n', 'a\tb', 'token=private', 'Bearer private', 'https://example.org', '%2F', 'x'.repeat(129), '中'.repeat(128)]) {
    assert.match(draftProblem({ ...data, fixed_params:[{ name:'filter', value }] }, 0), /固定参数/)
  }
  assert.match(draftProblem({ ...data, fixed_params:Array(13).fill(channel) }, 0), /12/)
})

test('POST 列表支持固定请求体、空首游标和联动页码，禁止隐式翻页和凭据', () => {
  const pagination = { mode:'cursor', param:'after', initial_cursor:'', cursor_path:'next', page_param:'pageNum', start:1 }
  const data = { template:'json_feed', site:'daily', name:'日报', section:'新闻', version:'1.0.0',
    start:'https://example.org/news', listing:'{"next":1}', second_listing:'{}', authorized:true, method:'POST',
    fixed_params:[{ name:'lang', value:'zh', location:'body' }], pagination }
  assert.equal(draftProblem(data,2,true), '')
  assert.equal(draftProblem({ ...data,pagination:{ ...pagination,initial_cursor:0 } },2,true), '')
  assert.match(draftProblem({ ...data,method:'GET' },0,true), /请求体/)
  assert.match(draftProblem({ ...data,pagination:null },0,true), /POST/)
  assert.match(draftProblem({ ...data,listing:'[]' },2,true), /首页/)
  for (const patch of [{ page_param:'lang' },{ page_param:'After' },{ initial_cursor:'Bearer private' },
    { initial_cursor:1 },{ initial_cursor:false },{ page_param:'' },{ param:'api-key' }]) {
    assert.ok(draftProblem({ ...data,pagination:{ ...pagination,...patch } },2,true))
  }
})

test('同址 POST 逐页对照，不把请求体摘要显示成缺失的 GET 样本', () => {
  const url = 'https://example.org/list?lang=zh'
  const pages = ['a','b'].map(key => url + '&__csi_post_sha256=' + key.repeat(64))
  const entries = [1,2].map(page => ({ request:{page}, response:{items:[]} }))
  const config = { samples:{ news:{[url]:entries} }, article_expectations:{pages,articles:{'https://example.org/a':{}}} }
  const text = JSON.stringify({config})
  assert.equal(articleComparison(text,'news',2).post,true)
  assert.deepEqual(sampleResources(text,'news',false),[])
  entries.pop()
  assert.match(articleComparison(JSON.stringify({config}),'news',2).error,/POST/)
})
