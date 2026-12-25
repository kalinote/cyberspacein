/** """统一消息类型名称，未知来源只显示分类占位。""" */
export function messageKindLabel(kind) {
  return ({
    text: '文本', image: '图片', audio: '音频', voice: '语音', file: '文件', sticker: '贴纸',
    video: '视频', video_note: '视频消息', animation: '动图', link: '链接', service: '服务事件',
    location: '位置', contact: '联系人', poll: '投票', story: '故事', dice: '骰子',
  })[kind] || '其他消息'
}

const clock = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })

/** """统一按设备时区展示时间，空日期不转换成纪元时间。""" */
export function messageDate(value, part = 'both') {
  if (!value) return '—'
  const date = new Date(value)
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

/** """只为文本内容和允许的公开链接分段，禁止把原消息作为 HTML 注入。""" */
export function splitMessage(text, marks, keyword = '') {
  if (!text) return []
  const ranges = []
  for (const note of marks) {
    const { start, end, text: original } = note.target.textOffset
    if (start >= 0 && end <= text.length && start < end && text.slice(start, end) === original) {
      ranges.push({ start, end, mark: note.id, color: note.meta.color })
    }
  }
  if (keyword) {
    const lower = text.toLowerCase()
    const term = keyword.toLowerCase()
    for (let i = lower.indexOf(term); i !== -1; i = lower.indexOf(term, i + term.length)) {
      ranges.push({ start: i, end: i + term.length, match: true })
    }
  }
  const edges = [...new Set([0, text.length, ...ranges.flatMap(r => [r.start, r.end])])].sort((a, b) => a - b)
  return edges.slice(1).map((end, index) => {
    const start = edges[index]
    const overlapping = ranges.filter(r => r.start <= start && end <= r.end)
    return { ...overlapping.find(r => r.mark), match: overlapping.some(r => r.match), text: text.slice(start, end) }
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
