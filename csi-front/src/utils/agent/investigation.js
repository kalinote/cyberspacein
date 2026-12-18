export const budgetFields = [
    ['seconds', '时限（秒）'], ['tokens', 'Token 数'], ['model_calls', '模型调用次数'],
    ['tool_calls', '工具调用次数'], ['external_calls', '外部调用次数'],
    ['failures', '失败次数'], ['cost_micros', '费用（百万分之一计费单位）'],
]

export const taskOutcomes = {
    succeeded: '达成目标', needs_review: '待核对', incomplete: '未完成', partial: '部分完成', failed: '失败',
}

export const reportStates = {
    draft: '草稿', submitted: '待审核', returned: '已退回', published: '已发布',
}

// 同一次提交超时重试沿用原编号，切换会话、成功提交或修改参数后使用新编号。
export function analysisRequest(payload, previous) {
    const signature = JSON.stringify(payload)
    if (previous?.signature === signature) return previous
    const bytes = crypto.getRandomValues(new Uint8Array(16))
    const id = Array.from(bytes, n => n.toString(16).padStart(2, '0')).join('')
    return { signature, data: { ...payload, request_id: id } }
}

export function budgetValues(limits) {
    return Object.fromEntries(Object.entries(limits).filter(([, value]) => Number.isSafeInteger(value) && value > 0))
}

export function taskLink(taskId, reportId) {
    return { name: 'Investigation', params: { taskId: taskId || '' }, query: reportId ? { report: reportId } : {} }
}

// 只构造系统内已有的来源路由，摘录与外部输入不作为跳转地址。
export function investigationSourceLink(source) {
    if (!source?.id) return ''
    const id = encodeURIComponent(source.id)
    const kind = source.entity_type || source.kind
    if (['article', 'forum', 'post', 'wiki'].includes(kind)) return `/details/${kind}/${id}`
    if (kind === 'evidence') return `/evidence/chains/${id}`
    if (kind === 'target') return `/studio/targets?target=${id}`
    if (kind === 'action') return `/action/${id}`
    return ''
}

export function compareConclusions(current, older) {
    const byId = new Map(older.map(item => [item.id, item]))
    const changes = []
    for (const item of current) {
        const before = byId.get(item.id)
        if (!before || JSON.stringify(item) !== JSON.stringify(before)) {
            changes.push({ id: item.id, change: before ? '变更' : '新增', before, current: item })
        }
        byId.delete(item.id)
    }
    for (const before of byId.values()) changes.push({ id: before.id, change: '移除', before })
    return changes
}

export function sessionLink(run) {
    return { name: 'agent-analysis-detail', params: { sessionId: run.session_id }, query: { agent_id: run.agent_id } }
}
