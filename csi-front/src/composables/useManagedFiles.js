import { computed, onScopeDispose, ref, shallowRef, toValue, watch } from 'vue'
import { fileApi, batchPath } from '@/api/files'
import { getAuthState } from '@/stores/auth'
import { safeMode } from '@/stores/safeMode'
import { useFileEntry, fileReading, resolvingFileEntry } from './useFileEntry'
import { mediaMap } from '@/utils/managedMedia'

/**
 * 批量解析当前页的可见业务记录。会话变化、翻页、版本切换时立即清除旧映射。
 * @param {string|Function} kind 原业务来源类型。
 * @param {object|Function} records 当前可见实体或当前页的实体列表。
 * @param {object} options 可选历史快照和仅列出文件模式。
 */
export function useManagedFiles(kind, records, { history = false, preview = true } = {}) {
  const entry = useFileEntry()
  const account = getAuthState()
  const items = shallowRef([])
  const busy = ref(false)
  const failed = ref(false)
  const revision = ref(0)
  const mode = ref('legacy')
  const active = computed(() => entry.value && fileReading.value.sources?.includes(toValue(kind)))
  const page = computed(() => {
    const list = toValue(records)
    const rows = new Map()
    for (const row of (Array.isArray(list) ? list : [list])) {
      const id = row?.uuid || row?.id
      if (!id) continue
      rows.set(id, {
        owner_id: String(id), version: String(row.media_version || row.safe_content_version || row.content_version || ''),
        ...(row.revision && toValue(kind) === 'wiki' ? { revision: Number(row.revision), history } : {})
      })
    }
    return Array.from(rows.values())
  })
  const source = computed(() => {
    if (!active.value || !page.value.length) return ''
    return JSON.stringify([
      toValue(kind), page.value, account.user?.uuid, account.sessionId, account.authorizationVersion,
      safeMode.value, fileReading.value.mode, revision.value
    ])
  })
  const waiting = computed(() => Boolean(preview && page.value.length && (resolvingFileEntry.value ||
    (busy.value && !items.value.length && fileReading.value.mode === 'managed'))))
  const mapping = computed(() => mediaMap(items.value, mode.value === 'managed', waiting.value))
  let abort, timer, serial = 0, renewals = 0

  /** """分批取回受控位置，续签只更新内存状态，媒体地址未变化时播放器无需重载。""" */
  async function load(refresh = false) {
    const current = ++serial
    abort?.abort()
    clearTimeout(timer)
    if (!refresh) {
      renewals = 0
      items.value = []
      mode.value = 'legacy'
    }
    failed.value = false
    busy.value = Boolean(source.value)
    if (!source.value) return
    abort = new AbortController()
    let expires = Infinity
    const all = []
    try {
      const owners = page.value
      for (let i = 0; i < owners.length; i += 50) {
        let cursor = null
        const seen = new Set()
        do {
          const { data } = await fileApi.owners({
            owner_type: toValue(kind), owners: owners.slice(i, i + 50), cursor, preview
          }, abort.signal)
          if (serial !== current) return
          mode.value = data.mode
          if (data.ticket) expires = Math.min(expires, Date.parse(data.ticket.expires_at))
          for (const item of data.items) {
            const url = item.actions.includes('preview') && data.ticket && data.mode === 'managed'
              ? batchPath(data.ticket, item.reference.id) : ''
            all.push({ ...item, url })
          }
          cursor = data.cursor
          if (cursor && seen.has(cursor)) throw new Error('文件翻页未前进')
          if (cursor) seen.add(cursor)
        } while (cursor)
      }
      all.sort((a, b) => a.reference.position - b.reference.position)
      renewals = 0
      items.value = all
      if (Number.isFinite(expires)) {
        timer = setTimeout(() => load(true), Math.max(30000, Math.min(expires - Date.now() - 60000, 530000)))
      }
    } catch {
      if (serial !== current) return
      failed.value = true
      if (refresh) {
        items.value = items.value.map(item => ({ ...item, url: '', blocked: item.blocked || Boolean(item.url) }))
        if (++renewals <= 3) timer = setTimeout(() => load(true), 15000 * 2 ** (renewals - 1))
      }
    } finally {
      if (serial === current) busy.value = false
    }
  }
  watch(source, () => load(), { immediate: true, flush: 'sync' })
  onScopeDispose(() => {
    serial++
    abort?.abort()
    clearTimeout(timer)
  })
  return { items, mapping, busy, failed, active, waiting, reload: () => revision.value++ }
}
