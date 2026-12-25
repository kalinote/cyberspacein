/** """从账号详情创建仅含可编辑字段的草稿，旧密码永不回填。""" */
export function accountDraft(data = {}) {
  const { username = '', phone = '', email = '' } = data.credentials || {}
  return {
    platform_id: data.platform_id || '', account_name: data.account_name || '',
    credentials: { username, phone, email, password: '' },
    environment: { proxy: data.environment?.proxy || '' },
    rate_limit: {
      strategy: data.rate_limit?.strategy || 'none',
      max_requests: data.rate_limit?.max_requests ?? 0,
      cooldown_seconds: data.rate_limit?.cooldown_seconds ?? 0,
    },
  }
}

/**
 * 只提交配置字段，显式关闭限流时保留已用额度。
 * @param {object} draft 当前表单。
 * @param {boolean} interactive 平台是否走独立的交互认证流程。
 * @returns {object} 账号新增和编辑请求。
 */
export function accountPayload(draft, interactive = false) {
  const { strategy, max_requests, cooldown_seconds } = draft.rate_limit
  const payload = {
    platform_id: draft.platform_id,
    account_name: draft.account_name.trim(),
    rate_limit: {
      strategy: strategy || 'none', cooldown_seconds: cooldown_seconds ?? 0,
      ...(strategy && strategy !== 'none' ? { max_requests } : {}),
    },
    environment: { proxy: draft.environment?.proxy?.trim() || null },
  }
  if (!interactive) {
    payload.credentials = Object.fromEntries(['username', 'password', 'phone', 'email']
      .filter(key => draft.credentials[key]).map(key => [key, draft.credentials[key]]))
  }
  return payload
}

export const COLLECTOR_COMPONENT_ID = '694251b96d9534925bd9f6f3'

/** """与后端一致，仅单站点的采集节点允许使用绑定的账号。""" */
export function collectorSite(data) {
  if (!data?.config?.related_components?.includes(COLLECTOR_COMPONENT_ID)) return ''
  if (data.config.builtin_key === 'telegram.collect') return 'telegram'
  const input = data.config.inputs?.find(item => item.name === 'platforms')
  const raw = data[input?.id]
  const value = raw?.type ? raw.value : raw
  const sites = [...new Set((Array.isArray(value) ? value : String(value || '').split(','))
    .filter(site => typeof site === 'string').map(site => site.trim()).filter(Boolean))]
  return sites.length === 1 && sites[0] !== 'telegram' ? sites[0] : ''
}

export const loginStates = {
  unsupported: '未接入交互登录', unbound: '未登录', pending: '验证中',
  ready: '已登录', check_required: '需检查登录', reauth_required: '需重新登录', logout_unconfirmed: '注销待核验',
}

/** """展示影响范围，不暴露其他用户的行动名称。""" */
export function impactSummary(impact) {
  const actions = impact?.active_actions || 0
  const blueprints = impact?.blueprints || 0
  return actions || blueprints ? `关联 ${blueprints} 个蓝图，${actions} 个未结束行动。操作可能中断后续采集。` : '当前没有关联的蓝图或未结束行动。'
}
