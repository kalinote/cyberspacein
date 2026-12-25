/** """与目录位置提示比较已可见资源的路径，忽略签名变化。访问控制始终由服务端完成。""" */
export function sameLocation(raw, match) {
  if (!raw || !Array.isArray(match) || !Number.isInteger(match[0]) || match[0] <= 0) return false
  try {
    const url = new URL(raw, 'https://local.invalid/')
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) return false
    const key = decodeURIComponent(url.pathname).split('/').slice(-match[0]).join('/')
    let code = 0xffffffff
    for (const byte of new TextEncoder().encode(key)) {
      code ^= byte
      for (let i = 0; i < 8; i++) code = (code >>> 1) ^ (code & 1 ? 0xedb88320 : 0)
    }
    return ((code ^ 0xffffffff) >>> 0) === match[1]
  } catch {
    return false
  }
}

/** """受限来源不能回落到直链，非受管且公开的历史位置保持原展示规则。""" */
export function publicMedia(raw) {
  if (typeof raw !== 'string' || /^\s*(?:javascript|vbscript|file):/i.test(raw)) return ''
  try {
    const path = decodeURIComponent(raw.split(/[?#]/, 1)[0]).replaceAll('\\', '/')
    if (/(?:^|\/)(?:files-private|analysis\/private|files\/content)(?:\/|$)/i.test(path)) return ''
  } catch {
    return ''
  }
  return raw
}

/**
 * 按字段和位置建立仅限本页、当前权限与当前版本的映射。
 * @param {Array} items 后端逐项验权的可见位置，不含存储键。
 * @param {boolean} managed 是否启用受控地址。
 * @param {boolean} waiting 是否仍在获取首批结果。
 */
export function mediaMap(items, managed, waiting = false) {
  const locations = new Map()
  const candidates = new Map()
  for (const item of items) {
    const ref = item.reference
    locations.set([ref.owner_id, ref.field, ref.slot].join('\0'), item)
    if (item.match) {
      const key = [ref.owner_id, ref.field].join('\0')
      if (!candidates.has(key)) candidates.set(key, [])
      candidates.get(key).push(item)
    }
  }
  return {
    managed, waiting,
    /** """媒体定位失败时只允许公开的旧地址，禁止从私有区域或受限位置回退。""" */
    bind(owner, field, slot, raw, allowMirror = false) {
      const original = publicMedia(raw)
      if (!original || waiting) return ''
      if (!managed) return original
      let item = locations.get([owner, field, slot].join('\0'))
      if (!item && allowMirror) {
        const list = candidates.get([owner, field].join('\0')) || []
        item = list.find(entry => (typeof allowMirror !== 'string' || entry.reference.slot.startsWith(allowMirror + '.markdown['))
          && sameLocation(original, entry.match))
      }
      if (item?.blocked) return ''
      if (item?.url && sameLocation(original, item.match)) return item.url
      return original
    }
  }
}

const sourceAttributes = ['src', 'data-lazyload', 'data-src', 'data-original', 'data-lazy-src', 'data-url', 'data-actualsrc', 'data-lazy', 'data-original-src']
const resources = 'img,video,audio,source,track,image,picture'

/**
 * 在惰性模板中绑定净化后的显示副本。原始稿、选区文字和导出数据保持不变。
 * @param {string} sanitized 已经过原页面净化的 HTML。
 * @param {object} mapping 该页的位置映射。
 * @param {object} row 业务记录。
 * @param {object} options Wiki 的媒体按已验证地址与所属章节展示。
 */
export function bindHtml(sanitized, mapping, row, { wiki = false } = {}) {
  if (!sanitized || !row || (!mapping.managed && !mapping.waiting && !/%|files-private|analysis\/private|files\/content/i.test(sanitized))) return sanitized
  const template = document.createElement('template')
  template.innerHTML = sanitized
  const tags = new Map()
  const owner = row.uuid || row.id
  const field = wiki ? 'content_tree' : row.safe_content_version?.length === 32 ? 'content' : 'safe_raw_content'
  for (const el of template.content.querySelectorAll('*')) {
    const tag = el.localName
    const index = tags.get(tag) || 0
    tags.set(tag, index + 1)
    const prefix = tag + '[' + index + '].'
    const resolve = (key, raw) => mapping.bind(owner, field, prefix + key, raw, wiki)
    for (const attr of ['style', ...(tag === 'style' ? ['textContent'] : [])]) {
      const css = attr === 'style' ? el.getAttribute('style') : el.textContent
      if (!css || !/url\(/i.test(css)) continue
      let n = 0
      const result = css.replace(/url\(\s*(['"]?)(.*?)\1\s*\)/gi, (before, _, url) => {
        const dest = resolve('css[' + n++ + ']', url)
        return !dest ? 'none' : dest === url ? before : 'url("' + dest + '")'
      })
      if (attr === 'style') el.setAttribute(attr, result)
      else el.textContent = result
    }
    if (tag === 'a' && el.hasAttribute('href') && !publicMedia(el.getAttribute('href'))) el.removeAttribute('href')
    if (!el.matches(resources)) continue
    const attrs = tag === 'image' ? ['href', 'xlink:href'] : sourceAttributes
    let replacement = '', denied = false
    for (const name of attrs) {
      const raw = el.getAttribute(name)
      if (!raw) continue
      const dest = resolve(name, raw)
      if (!dest) denied = true
      else if (dest !== raw) replacement ||= dest
    }
    if (denied || replacement) {
      for (const attr of [...attrs, 'srcset', 'data-srcset']) el.removeAttribute(attr)
      if (!denied) el.setAttribute(tag === 'image' ? 'href' : 'src', replacement)
    } else {
      for (const name of ['srcset', 'data-srcset']) {
        const values = el.getAttribute(name)
        if (!values) continue
        let count = 0, skip = false
        const next = values.replace(/(^|,)(\s*)(data:[^\s]+|[^,\s]+)([^,]*)/g, (all, separator, pad, url, rest) => {
          const dest = resolve('srcset[' + count++ + ']', url)
          if (!dest) skip = true
          return separator + pad + dest + rest
        })
        if (skip) el.removeAttribute(name)
        else el.setAttribute(name, next)
      }
    }
    if (tag === 'video') {
      const poster = el.getAttribute('poster') || el.getAttribute('data-poster')
      if (!poster) continue
      const dest = resolve('poster', poster)
      if (dest !== poster) {
        el.removeAttribute('data-poster')
        if (dest) el.setAttribute('poster', dest)
        else el.removeAttribute('poster')
      }
    }
  }
  return template.innerHTML
}
