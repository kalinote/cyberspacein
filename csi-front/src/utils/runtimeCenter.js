/** 合并候选目录与实际发布指针，避免把最新上传误作当前版本。 */
export function releases(catalog) {
  const published = new Map((catalog.published || []).map(row => [row._id, row]))
  return Object.entries(catalog.versions || {}).flatMap(([id, versions]) => {
    const current = published.get(id)
    return Object.entries(versions).map(([version, record]) => {
      const active = current?.mode === 'activate' && current.release?.sha256 === record.release.sha256
      const previous = current?.versions?.[version.replaceAll('.', '_')]
      const live = versions[current?.release?.version]?.manifest
      const changes = live ? [...new Set([...Object.keys(live), ...Object.keys(record.manifest)])]
        .filter(key => JSON.stringify(live[key]) !== JSON.stringify(record.manifest[key]))
        .map(key => ({ key, from: live[key], to: record.manifest[key] })) : []
      const canFallback = catalog.crawlab_enabled !== false && (record.manifest.type !== 'collector' ||
        (catalog.legacy_collectors || []).includes(record.manifest.id))
      return { ...record, id, version, current, active, changes, canFallback, rollback: Boolean(previous && !active),
        group: record.manifest.type === 'collector' ? 'collectors' : 'components',
        status: active ? '已生效' : !record.tested ? '未试跑' : previous ? '历史版本' : '待发布' }
    })
  })
}

/** 将存储状态和租约换成可操作的运行阶段。 */
export function runStage(row, waiting = false, now = Date.now()) {
  if (waiting) return ['ready', 'queued'].includes(row.status) ? '等待调度' : '等待上游'
  if (['dispatched', 'running'].includes(row.status) && row.lease_expires_at && Date.parse(row.lease_expires_at) < now) {
    return row.status === 'running' ? '心跳过期' : '启动超期'
  }
  if (row.status === 'dispatched' && row.execution_backend === 'local' && !row.claimed) return '等待容量'
  if (row.status === 'failed' && !row.started_at) return '启动失败'
  return ({ created: '等待派发', dispatched: '启动中', running: '运行中', failed: '执行失败',
    cancelled: '已取消', succeeded: '已完成', timed_out: '已超时' })[row.status] || '未知'
}

/** 拒绝误选生产样本，服务端再次校验。 */
export function sampleData(text, collector = false) {
  const data = JSON.parse(text)
  if (!data || Array.isArray(data) || typeof data !== 'object' || !Object.keys(data).length ||
      (collector && Object.keys(data.outputs || {}).length) ||
      [data.inputs, data.outputs].some(group => Array.isArray(group) || Object.values(group || {}).some(item => item?.type !== 'value'))) {
    throw new Error('只能使用无业务输出的脱敏样本')
  }
  return data
}

/** 按设定条数或最大样本页估算列表与详情请求，不预扣重复文章。 */
export function requestEstimate(data) {
  const { max_pages: pages, request_budget: budget, short_size: threshold } = data.policy
  const hybrid = data.template === 'json_html'
  let size = data.pagination?.size || threshold || 0
  if (hybrid && !size) {
    for (const text of [data.listing, data.second_listing]) {
      try {
        let nodes = [JSON.parse(text)]
        for (let depth = 0; depth <= 2; depth++) {
          const children = []
          for (const node of nodes) {
            if (Array.isArray(node)) {
              if (node.every(row => row && typeof row === 'object' && !Array.isArray(row))) size = Math.max(size, node.length)
            } else if (node && typeof node === 'object') children.push(...Object.values(node))
          }
          nodes = children
        }
      } catch { /* 录入期间允许 JSON 尚未填写完整。 */ }
    }
  }
  const details = hybrid ? size * pages : 0
  const total = pages + details
  return { total, details, unknown:hybrid && !size, over:total > budget, fullPages:Math.floor(budget / (1 + (hybrid ? size : 0))) }
}

/** PC 一次校验全部输入，移动端逐步检查到当前页面。 */
export function draftProblem(data, step = 2, paged = false) {
  if (!/^[a-z][a-z0-9_]{0,63}$/.test(data.site)) return '站点标识以小写字母开头，只能包含小写字母、数字和下划线'
  if (!data.name.trim() || !data.section.trim()) return '请填写名称和栏目'
  if (!/^\d{1,6}\.\d{1,6}\.\d{1,6}$/.test(data.version)) return '请填写三段数字版本号，例如 1.0.0'
  if (!/^https:\/\/(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}(?:\/[a-zA-Z0-9._~/-]*)?$/.test(data.start) || data.start.length > 512) {
    return '请使用不含凭据、查询参数或片段的 HTTPS 栏目地址'
  }
  const post = data.method === 'POST'
  if (post && (!['json_feed','json_html'].includes(data.template) || (paged && !data.pagination))) return 'POST 多页列表须选择页码、偏移量或游标'
  const fixed = data.fixed_params ?? []
  if (!Array.isArray(fixed) || fixed.length > 12) return '最多添加 12 个固定查询参数'
  if (['json_feed', 'json_html'].includes(data.template)) {
    const paging = paged && data.pagination
    const field = key => /^[a-z_][a-z0-9_-]{0,47}$/i.test(key) && !/secret|password|token|cookie|session|api_?key|authorization/i.test(key)
    const publicName = key => {
      const normalized = key.toLowerCase().replace(/[_-]/g, '')
      return field(key) && field(normalized) && !/accesskey|privatekey|appkey|authkey|passwd|signature|signkey|credential|jwt|csrf|xsrf|bearer|redirect|callback|^(x?auth(?!or)|oauth)|(?:url|uri)$|^(key|pwd|sig|sign|apisign|sid)$/.test(normalized)
    }
    const invalidValue = value => typeof value !== 'string' || !value.trim() || [...value].length > 128 ||
          /[\p{C}\p{Z}]/u.test(value.replaceAll(' ', '')) ||
          /:\/\/|^\s*\/\/|^\s*(?:basic|bearer)\s|(?:^|[?&;\s])(?:token|cookie|authorization|api[_-]?key|password|signature)\s*[:=]|^eyJ[\w-]+\.[\w-]+\.|%[0-9a-f]{2}/i.test(value)
    const reserved = new Set([paging?.param?.toLowerCase(), paging?.size_param?.toLowerCase(), paging?.page_param?.toLowerCase()])
    let encodedLength = 0
    for (const [i, item] of fixed.entries()) {
      const { name, value, location = 'query' } = item || {}
      const key = typeof name === 'string' ? name.toLowerCase() : ''
      if (!publicName(key)) return '第 ' + (i + 1) + ' 个固定参数名无效，禁止凭据、签名和跳转参数'
      if (reserved.has(key)) return '固定参数名不能重复或与分页、条数参数同名'
      reserved.add(key)
      if (invalidValue(value)) return '第 ' + (i + 1) + ' 个固定参数需填写 1 至 128 个字符的未编码公开文本，禁止凭据和网址'
      if (location === 'body' && post) continue
      if (location !== 'query') return '仅 POST 可填写固定请求体参数'
      encodedLength += (encodedLength ? 1 : 0) + key.length + 1 + encodeURIComponent(value).replace(/%20/g, '+').replace(/[!'()*]/g, '%00').length
    }
    if (encodedLength > 1024) return '固定参数编码后不能超过 1024 个字符'
    const policy = paged && data.policy
    if (policy) {
      const { max_pages: pages, request_budget: budget, stop, flag_path: path = '', short_size: size } = policy
      if (!Number.isInteger(pages) || pages < 2 || pages > 100) return '页数上限须为 2 至 100 的整数'
      if (!Number.isInteger(budget) || budget < 2 || budget > 2000) return '请求预算须为 2 至 2000 的整数'
      if (stop === 'short' && (!Number.isInteger(size) || size < 1 || size > 100 || (paging?.size && paging.size !== size))) return '请填写 1 至 100 的短页条数，与每页条数保持一致'
      if (['has_more', 'is_end'].includes(stop) && (path.split('.').length > 4 || !path.split('.').every(field))) return '请填写一至四层结束字段路径'
    }
    if (paging) {
      const { mode, param, size_param: sizeParam = '', size, start, cursor_path: path = '' } = paging
      if (!param || !field(param) || (sizeParam && !field(sizeParam))) return '请使用普通分页参数名，不能包含凭据'
      if (sizeParam.toLowerCase() === param.toLowerCase()) return '分页参数名不能重复'
      if (sizeParam || size != null || mode === 'offset') {
        if (!sizeParam || !Number.isInteger(size) || size < 1 || size > 100) return '请同时填写条数参数名和每页条数（1 至 100）'
      }
      if (post && (!publicName(param) || (sizeParam && !publicName(sizeParam)))) return 'POST 分页参数须为公开字段名'
      if (mode === 'cursor') {
        const { initial_cursor: initial, page_param: page = '' } = paging
        if (initial != null && (!publicName(param) || (initial !== '' && !Number.isSafeInteger(initial) && invalidValue(initial)))) return '首请求游标仅支持公开短文本、整数或空串'
        if (page || start != null) {
          if (!publicName(page) || [param.toLowerCase(),sizeParam.toLowerCase()].includes(page.toLowerCase()) ||
              !Number.isInteger(start) || start < 0 || start > 1000000) return '联动页码须同时指定独立参数名和起始页码'
        }
        if (path.split('.').length > 4 || !path.split('.').every(field)) return '请填写一至四层游标路径，例如 meta.next_cursor'
      } else if (!Number.isInteger(start) || start < 0 || start > 1000000) return '分页起始值须为 0 至 1000000 的整数'
    }
    for (const [index, key] of ['listing', 'second_listing'].entries()) {
      if (step <= index || (index === 1 && !paged)) continue
      try {
        const value = JSON.parse(data[key])
        if (!value || typeof value !== 'object' || (post && Array.isArray(value))) throw new Error()
        if (policy?.flag_path) {
          const flag = policy.flag_path.split('.').reduce((obj, name) => obj?.[name], value)
          if (typeof flag !== 'boolean') return (index ? '第二页' : '首页') + '结束字段须为布尔值'
          if (!index && flag === (policy.stop === 'is_end')) return '首页结束标志与第二页样本冲突'
        }
        if (!index && paging?.mode === 'cursor') {
          const cursor = paging.cursor_path.split('.').reduce((obj, name) => obj?.[name], value)
          if (paging.initial_cursor != null && String(paging.initial_cursor) === String(cursor)) return '首页返回游标与首请求游标重复'
          if (!(typeof cursor === 'string' && cursor.trim() && [...cursor].length <= 512) && !Number.isInteger(cursor)) return '首页缺少有效的下一页游标'
        }
      } catch { return index ? '请提供有效的第二页 JSON 响应' : '请提供有效的首页 JSON 响应' }
    }
  } else {
    if (fixed.length) return '固定查询参数仅适用于 JSON 列表接口'
    if (step >= 1 && !data.listing.trim()) return '请提供列表页 HTML 片段'
    if (paged && step >= 2 && !data.second_listing?.trim()) return '请提供第二页列表 HTML 片段'
  }
  const last = paged ? 3 : 2
  if (step >= last && data.template !== 'json_feed' && !data.detail?.trim()) return '请提供详情页 HTML 片段'
  if (step >= last && !data.authorized) return '请确认采集授权和样本脱敏'
  return ''
}

// 同址 POST 的请求体摘要只用于审核对照，响应数组在完整 JSON 中编辑。
const postPage = /[?&]__csi_post_sha256=[a-f0-9]{64}$/

/** 在批准 JSON 采集器前核对列表样本、预期地址和字段类型。 */
export function articleComparison(text, site, minimumPages, hybrid = false, policy = null) {
  let config
  try { config = JSON.parse(text)?.config }
  catch { return { error: '请检查样本 JSON 格式' } }
  const { pages, articles } = config?.article_expectations || {}
  if (!Array.isArray(pages) || pages.length < minimumPages || pages.length > 100 || new Set(pages).size !== pages.length) {
    return { error: 'article_expectations.pages 需要 ' + minimumPages + ' 至 100 个不重复的页面地址' }
  }
  if (!articles || typeof articles !== 'object' || Array.isArray(articles) ||
      !Object.keys(articles).length || Object.keys(articles).length > 1000) {
    return { error: '请在 article_expectations.articles 中填写 1 至 1000 篇文章的预期' }
  }
  for (const [index, page] of pages.entries()) {
    const value = config.samples?.[site]?.[page]
    if (typeof page === 'string' && value === undefined && postPage.test(page)) {
      const entries = config.samples?.[site]?.[page.replace(postPage, '')]
      if (!Array.isArray(entries) || entries.length !== pages.length ||
          !entries.every(item => [item?.request,item?.response].every(v => v && typeof v === 'object' && !Array.isArray(v)))) {
        return { error:'请在完整 JSON 中按页填写 POST 请求与响应对象' }
      }
      continue
    }
    if (typeof page !== 'string' || typeof value !== 'string') return { error: '第 ' + (index + 1) + ' 页缺少 JSON 文本样本' }
    try { JSON.parse(value) }
    catch { return { error: '第 ' + (index + 1) + ' 页响应不是有效的 JSON 文本' } }
  }
  let titles = 0, bodies = 0
  for (const [url, entry] of Object.entries(articles)) {
    if (hybrid) {
      const detail = config.samples?.[site]?.[url]
      if (pages.includes(url) || typeof detail !== 'string' || !detail.trim()) {
        return { error: '请补充独立的 HTML 详情样本 ' + url.split(/[?#]/)[0].slice(0, 160) }
      }
    }
    if (!entry || typeof entry !== 'object' || Array.isArray(entry) ||
        Object.entries(entry).some(([key,value]) => !['title','contains'].includes(key) || typeof value !== 'string' || !value.trim())) {
      return { error: '每篇预期须为对象，可填写非空的 title 和 contains' }
    }
    if (entry.title) titles++
    if (entry.contains) bodies++
  }
  const summary = { pages: pages.length, articles: Object.keys(articles).length, titles, bodies }
  if (pages.some(page => postPage.test(page) && config.samples?.[site]?.[page] === undefined)) summary.post = true
  if (policy) {
    summary.requests = summary.pages + (hybrid ? summary.articles : 0)
    if (summary.pages > policy.max_pages || summary.requests > policy.request_budget) {
      return { error: "样本需要 " + summary.pages + " 页、" + summary.requests + " 次请求，超过候选包的页数或请求预算" }
    }
  }
  return summary
}

/** 核对 SDK 各类别计数，历史记录缺少统计时不展示。 */
export function siteRequests(stats) {
  if (!stats || typeof stats.offline !== 'boolean') return null
  const labels = { listing:'列表', detail:'详情', media:'媒体', auxiliary:'辅助', redirect:'重定向' }
  if (![...Object.keys(labels), 'sent', 'total', 'limit'].every(key => Number.isSafeInteger(stats[key]) && stats[key] >= 0)) return null
  const rows = Object.entries(labels).map(([key, label]) => ({ label, count:stats[key] }))
  if (!stats.limit || stats.total > stats.limit || stats.sent > stats.total ||
      (stats.offline && stats.sent) || rows.reduce((sum, row) => sum + row.count, 0) !== stats.total) return null
  return { rows, remaining:stats.limit - stats.total, total:stats.total, limit:stats.limit, sent:stats.sent, offline:stats.offline }
}

/** 按完整地址编辑文本样本，列表只展示脱敏路径，并补出预期中缺失的响应。 */
export function sampleResources(text, site, hybrid, issues = []) {
  let config
  try { config = JSON.parse(text)?.config } catch { return [] }
  const responses = config?.samples?.[site]
  if (!responses || typeof responses !== 'object' || Array.isArray(responses)) return []
  const expected = config.rule_expectations || config.article_expectations
  const pages = Array.isArray(expected?.pages) ? expected.pages : []
  const details = hybrid || config.rule_expectations ? Object.keys(expected?.articles || {}) : []
  const keys = new Set([...pages, ...details, ...Object.keys(responses)])
  const problems = new Set(issues.map(issue => issue.url))
  const rows = []
  for (const url of keys) {
    if (typeof url !== 'string' || !url.startsWith('https://')) continue
    const value = responses[url]
    if (value === undefined && postPage.test(url)) continue
    if (value !== undefined && typeof value !== 'string') continue
    const path = url.split(/[?#]/)[0]
    const missing = value === undefined
    const label = pages.includes(url) ? '列表' : details.includes(url) ? '详情' : '响应'
    rows.push({ url, path, label, missing, problem:missing || problems.has(path), value:value ?? '' })
  }
  return rows.sort((a,b) => Number(b.problem) - Number(a.problem))
}

/** 比较相邻报告的可见问题。按原因和脱敏地址逐次匹配，缺页时不推断问题消失。 */
export function trialIssues(before, after) {
  if (!Array.isArray(before?.issues) || !Array.isArray(after?.issues)) return null
  const previous = [...before.issues]
  const remaining = [], added = []
  const incomplete = before.errors !== previous.length || after.errors !== after.issues.length
  for (const issue of after.issues) {
    const index = previous.findIndex(old => old.reason === issue.reason && old.url === issue.url)
    if (index === -1) added.push(issue)
    else remaining.push(...previous.splice(index, 1))
  }
  return { remaining, added, absent:previous, incomplete }
}
