export const credentialTemplates = [
  { label: 'API ID + Hash', keys: ['api_id', 'api_hash'] },
  { label: 'OAuth 客户端', keys: ['client_id', 'client_secret'] },
  { label: 'API Key', keys: ['api_key'] },
  { label: 'Token', keys: ['token'] },
  { label: 'Cookie', keys: ['cookie'] },
  { label: 'Session', keys: ['session'] },
  { label: '自定义', keys: [''] },
]

/** 校验公开字段名，拒绝大小写歧义。 */
function checkNames(names) {
  if (names.some(name => !/^[a-zA-Z_][a-zA-Z0-9_.-]{0,63}$/.test(name))) {
    throw new Error('字段名以英文字母或下划线开头，限 64 位，可含数字、点和短横线')
  }
  if (new Set(names.map(name => name.toLowerCase())).size !== names.length) {
    throw new Error('字段名不能重复，请直接替换原字段')
  }
}

/**
 * 本地解析单层 JSON，不把解析器错误片段或文件内容带入提示。
 * @param {string} source 用户选择的文件内容。
 * @returns {Array} 已校验的待写入字段。
 */
export function parseCredentialFile(source) {
  let input
  try {
    input = JSON.parse(source)
  } catch {
    throw new Error('文件不是有效的 JSON')
  }
  if (!input || typeof input !== 'object' || Array.isArray(input)) throw new Error('请使用单层 JSON 对象')
  const names = Object.keys(input)
  if (!names.length || names.length > 32) throw new Error('请提供 1 至 32 个字段')
  checkNames(names)
  const fields = names.map(name => {
    const value = input[name]
    if (typeof value !== 'string' && !Number.isSafeInteger(value)) {
      throw new Error('字段值仅支持文本或安全整数，长编号请用引号包裹')
    }
    if (!String(value).trim() || String(value).length > 65536) throw new Error('请检查空值或过长的字段')
    return { name, value: String(value) }
  })
  // 单层对象中仅属性名后面能紧接冒号，JSON.parse 会静默覆盖完全同名的键。
  if (Array.from(source.matchAll(/"(?:[^"\\]|\\.)*"\s*:/g)).length !== names.length) {
    throw new Error('文件中含有重复字段或嵌套内容')
  }
  return fields
}

/**
 * 只提交用户本次输入的值，空白的已存字段保持原样。
 * @param {object} info 服务端返回的只读状态。
 * @param {Array} rows 编辑行。
 * @param {string} expiry 本地时间输入值。
 * @returns {object} 带乐观锁的增量请求。
 */
export function credentialPayload(info, rows, expiry) {
  const names = rows.map(row => row.name.trim())
  checkNames(names)
  const fields = [], remove = []
  for (const [i, row] of rows.entries()) {
    if (row.remove) remove.push(row.name)
    else if (row.value || !row.saved) {
      if (!row.value.trim() || row.value.length > 65536) throw new Error('请填写非空凭据值，每项最多 65536 字符')
      fields.push({ name: names[i], value: row.value })
    }
  }
  if (rows.length - remove.length < 1 || rows.length - remove.length > 32) throw new Error('请保留 1 至 32 个字段，删除整组请使用清空')
  const result = { action: 'save', revision: info.revision, fields, remove }
  if (expiry && !(Date.parse(expiry) > Date.now())) throw new Error('请选择未来时间或取消到期限制')
  if (expiry !== localExpiry(info.expires_at)) result.expires_at = expiry ? new Date(expiry).toISOString() : null
  if (!fields.length && !remove.length && !('expires_at' in result)) throw new Error('没有需要保存的更改')
  return result
}

/** 将服务端时间转换为本地日期时间控件所需的分钟值。 */
export function localExpiry(value) {
  if (!value) return ''
  const date = new Date(value)
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16)
}
