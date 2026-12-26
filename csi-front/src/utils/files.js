export const fileKinds = {
  image: '图片', video: '视频', audio: '音频', document: '文档', archive: '压缩包', snapshot: '快照', other: '其他'
}
export const sourceKinds = {
  article: '文章', forum: '论坛', post: '贴文', message: '消息', platform: '平台', wiki: 'Wiki', manual: '个人上传'
}
export const roles = {
  inline: '正文插图', content: '正文媒体', cover: '封面', poster: '视频海报', attachment: '附件',
  avatar: '头像', logo: '标志', screenshot: '截图', snapshot: '快照', thumbnail: '缩略图'
}
export const archiveLabels = {
  archived: '已归档', metadata_only: '仅有描述', external: '外部链接', failed: '归档失败', pending: '处理中',
  restricted: '受限', skipped: '已跳过', unresolved: '待核对', expired: '已过期'
}
export const fileLabels = {
  available: '可用', pending: '处理中', quarantined: '已隔离', missing: '文件缺失', corrupted: '已损坏', deleted: '已删除'
}
export const verification = {
  verified: '字节已校验', metadata_checked: '已核对对象头', unverified: '未验算', mismatch: '校验不一致'
}
export const kindIcons = {
  image: 'Picture', video: 'VideoCamera', audio: 'Headset', document: 'Document', archive: 'Folder',
  snapshot: 'Monitor', other: 'Files'
}

/** """使用二进制单位显示字节数，未知长度单独展示。""" */
export function formatBytes(value) {
  if (!Number.isFinite(value) || value < 0) return '大小未知'
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB']
  const i = Math.min(4, Math.floor(Math.log(Math.max(1, value)) / Math.log(1024)))
  return `${Number((value / 1024 ** i).toFixed(i ? 1 : 0))} ${units[i]}`
}

/** """将 MongoDB 返回的 UTC 时间在本地显示，避免重复转换已有时区。""" */
export function fileTime(value) {
  if (!value) return '—'
  const date = new Date(/[Zz]|[+-]\d\d:\d\d$/.test(value) ? value : value + 'Z')
  return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString('zh-CN', { hour12: false })
}

/** """未保留文件名时采用可见业务来源和用途，避免将推测名称当作原名。""" */
export function fileName(item) {
  const ref = item?.reference
  if (!ref) return '未命名文件'
  if (ref.name) return ref.name
  const kind = roles[ref.role] || fileKinds[item.file?.file_type] || '文件'
  return `${ref.title || sourceKinds[ref.owner_type] || kind} · ${kind} ${ref.position + 1}`
}

/** """历史修订链接仅作为查看相应版本记录的入口，消息按 CSI UUID 定位。""" */
export function sourcePath(ref) {
  if (!ref?.owner_id || !['article', 'post', 'forum', 'message', 'wiki', 'platform'].includes(ref.owner_type)) return ''
  const id = encodeURIComponent(ref.owner_id)
  const history = ref.owner_type === 'wiki' && ref.layer?.startsWith('wiki_revision:') && Number.isInteger(ref.revision)
  return `/details/${ref.owner_type}/${id}` + (history ? '?revision=' + ref.revision : '')
}

/**
 * 规范化检索范围。文件名不进入浏览器地址或搜索历史。
 * @param {object} filters 页面筛选值。
 * @param {string} term 原名开头或完整 SHA-256。
 * @returns {object} 允许提交的目录条件。
 */
export function fileQuery(filters, term) {
  const values = {}
  if (typeof filters.is_orphan === 'boolean') values.is_orphan = filters.is_orphan
  for (const key of ['file_type', 'owner_type', 'role', 'archive_status', 'status', 'platform', 'mime_type']) {
    if (filters[key]?.trim()) values[key] = filters[key].trim()
  }
  for (const key of ['size_min', 'size_max', 'width_min', 'height_min', 'duration_min', 'duration_max']) {
    if (filters[key] == null || filters[key] === '') continue
    const unit = key.startsWith('size') ? 1024 ** 2 : key.startsWith('duration') ? 1000 : 1
    const number = Math.round(Number(filters[key]) * unit)
    if (!Number.isSafeInteger(number) || number < 0) throw new Error('请输入有效的非负数')
    values[key] = number
  }
  for (const key of ['start', 'end']) {
    if (!filters[key]) continue
    const date = new Date(filters[key] + 'T00:00:00')
    if (Number.isNaN(date.getTime())) throw new Error('请输入有效日期')
    if (key === 'end') date.setDate(date.getDate() + 1)
    values[key] = date.toISOString()
  }
  const word = term.trim()
  if (word) values[/^[a-fA-F0-9]{64}$/.test(word) ? 'sha256' : 'name'] = word
  if (values.size_min > values.size_max || values.duration_min > values.duration_max ||
      (values.start && values.end && values.start >= values.end)) {
    throw new Error('筛选范围的下限不能超过上限')
  }
  return values
}
