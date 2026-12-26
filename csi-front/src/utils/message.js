/** """统一消息类型名称，未知来源只显示分类占位。""" */
export function messageKindLabel(kind) {
  return ({
    text: '文本', image: '图片', audio: '音频', voice: '语音', file: '文件', sticker: '贴纸',
    video: '视频', video_note: '视频消息', animation: '动图', link: '链接', service: '服务事件',
    location: '位置', contact: '联系人', poll: '投票', story: '故事', dice: '骰子',
  })[kind] || '其他消息'
}

/** """将检索页和重点列表中的两种消息角色合并为一个实体类型。""" */
export function searchCategories(categories, canReadMessages) {
  const visible = canReadMessages ? ['article', 'forum', 'post', 'conversation', 'message'] : ['article', 'forum', 'post']
  const chosen = categories.length ? categories.filter(v => visible.includes(v)) : canReadMessages ? visible : []
  if (categories.length && !chosen.length) return null
  const roles = chosen.filter(v => ['conversation', 'message'].includes(v))
  return {
    ...(chosen.length ? { entity_type: [...new Set(chosen.map(v => v === 'conversation' ? 'message' : v))] } : {}),
    ...(roles.length ? { message_records: roles } : {})
  }
}

export const memberRoles = { owner: '群主', admin: '管理员', member: '成员', restricted: '受限成员' }
export const memberStates = { active: '已观察到', left: '已退出', banned: '已封禁' }
export const syncReasons = {
  hidden: '平台隐藏了成员名单', restricted: '名单受限', permission: '当前身份无权访问', repeated: '名单页重复，已停止翻页',
  budget: '本轮预算已用完，可续跑', unresolved: '部分用户未核实', incomplete: '只统计实际可见的成员',
  missing: '平台未返回部分消息，保留原记录', pending: '等待存储回执', overdue: '回执已等待超过 10 分钟',
  network: '网络中断', proxy: '代理不可用', limited: '平台要求等待', expired: '账号会话已失效',
  banned: '账号已停用', captcha: '需要人工验证', risk: '账号操作受限', rpc: '平台请求失败',
  denied: '站点访问受限', interrupted: '本轮中断', identity: '账号身份不匹配', feedback: '账号反馈未确认',
}

const clock = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })

/** """统一按设备时区展示时间，空日期不转换成纪元时间。""" */
export function messageDate(value, part = 'both') {
  if (!value) return '—'
  // 同步记录从 MongoDB 读出时可能省略 UTC 后缀，平台消息保留原时区。
  const utc = typeof value === 'string' && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?$/.test(value)
  const date = new Date(utc ? value + 'Z' : value)
  if (Number.isNaN(date.getTime())) return '—'
  const day = [date.getFullYear(), String(date.getMonth() + 1).padStart(2, '0'), String(date.getDate()).padStart(2, '0')].join('-')
  return part === 'day' ? day : part === 'time' ? clock.format(date) : day + ' ' + clock.format(date)
}

/** """将本地自然日转为左闭右开的 UTC 时间范围。""" */
export function dayRange(value) {
  if (!value) return {}
  const start = new Date(value + 'T00:00:00')
  const end = new Date(start)
  end.setDate(start.getDate() + 1)
  return { start: start.toISOString(), end: end.toISOString() }
}

const segmenter = typeof Intl.Segmenter === 'function' ? new Intl.Segmenter('zh', { granularity: 'grapheme' }) : null

/** """按 UTF-16 坐标扩展到整枚组合表情，避免切开代理对、肤色及零宽连接序列。""" */
export function wholeSelection(text, start, end, parts = segmenter?.segment(text)) {
  if (!parts || start < 0 || start >= end || end > text.length) return { start, end }
  const first = parts.containing(start)
  const last = parts.containing(end - 1)
  return { start: first.index, end: last.index + last.segment.length }
}

/** """同会话的相册共用一个预览集合，每条消息仍保留独立的顺序和锚点。""" */
export function messageAlbums(rows) {
  const groups = new Map()
  const result = new Map()
  for (const row of rows) {
    if (!row.media_group_id || !row.conversation_id || !row.media_resources?.length) continue
    const key = row.conversation_id + ':' + row.media_group_id
    if (!groups.has(key)) groups.set(key, [])
    const group = groups.get(key)
    group.push(row)
    result.set(row.uuid, group)
  }
  return result
}

/** """仅在纯文字上标出选区、关键词与已校对的语义区间，不把链接和消息作为 HTML 注入。""" */
export function splitMessage(text, marks, keyword = '', spans = []) {
  if (!text) return []
  const ranges = []
  for (const note of marks) {
    if (note.meta?.content_stale) continue
    const { start, end, text: original } = note.target.textOffset
    if (start >= 0 && end <= text.length && start < end && text.slice(start, end) === original) {
      ranges.push({ start, end, mark: note.id, color: note.meta.color })
    }
  }
  if (keyword) {
    const pattern = new RegExp(keyword.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'giu')
    for (const match of text.matchAll(pattern)) {
      ranges.push({ start: match.index, end: match.index + match[0].length, match: true })
    }
  }
  for (const span of spans) {
    if (['emoji', 'link', 'mention'].includes(span.type) && span.start >= 0 && span.end <= text.length && span.start < span.end) {
      ranges.push({ start: span.start, end: span.end, type: span.type })
    }
  }
  if (!ranges.length) return [{ text, match: false }]
  const parts = segmenter?.segment(text)
  for (const range of ranges) Object.assign(range, wholeSelection(text, range.start, range.end, parts))
  const edges = [...new Set([0, text.length, ...ranges.flatMap(r => [r.start, r.end])])].sort((a, b) => a - b)
  return edges.slice(1).map((end, index) => {
    const start = edges[index]
    const overlapping = ranges.filter(r => r.start <= start && end <= r.end)
    return { ...overlapping.find(r => r.mark), type: overlapping.find(r => r.type)?.type,
      match: overlapping.some(r => r.match), text: text.slice(start, end) }
  })
}

/** """根据文件大小选择单位，缺失时保持空白。""" */
export function fileSize(bytes) {
  if (!Number.isFinite(bytes)) return ''
  if (bytes < 1024) return bytes + ' B'
  return bytes < 1048576 ? (bytes / 1024).toFixed(1) + ' KB' : (bytes / 1048576).toFixed(1) + ' MB'
}

/** """按来源键去重并保留接口提供的时序，超出窗口时淘汰远端的批次。""" */
export function mergeStream(rows, page, older, max = 300) {
  const list = older ? [...page, ...rows] : [...rows, ...page]
  const distinct = [...new Map(list.map(row => [row.uuid, row])).values()]
  return older ? distinct.slice(0, max) : distinct.slice(-max)
}
