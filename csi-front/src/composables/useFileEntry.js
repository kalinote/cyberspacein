import { computed, ref, shallowRef, watch } from 'vue'
import { fileApi } from '@/api/files'
import { getAuthState } from '@/stores/auth'
import { PERM } from '@/utils/permissions'
import { hasPerm } from '@/utils/permissionKit'

const enabled = ref(false)
export const fileReading = shallowRef({ mode: 'legacy', sources: [] })
export const resolvingFileEntry = ref(false)
let lastKey = ''
let generation = 0

/** """同一登录会话复用一次入口探测，关闭或旧 API 不影响原有导航。""" */
export function useFileEntry() {
  const canSee = computed(() => hasPerm(PERM.pages.files.visible) && hasPerm(PERM.pages.files.access)
    && hasPerm(PERM.operations.files.catalog.read))
  watch(() => {
    const account = getAuthState()
    return account.accessToken && canSee.value ? [account.sessionId, account.authorizationVersion, account.user?.uuid].join(':') : ''
  }, async key => {
    if (key === lastKey) return
    lastKey = key
    const request = ++generation
    enabled.value = false
    resolvingFileEntry.value = Boolean(key)
    fileReading.value = { mode: 'legacy', sources: [] }
    if (!key) return
    try {
      const { data } = await fileApi.capabilities()
      if (request === generation) {
        enabled.value = data.enabled
        if (data.enabled && data.reading) fileReading.value = data.reading
      }
    } catch {
      // 旧版后端没有文件入口，保留原业务展示。
    } finally {
      if (request === generation) resolvingFileEntry.value = false
    }
  }, { immediate: true, flush: 'sync' })
  return computed(() => canSee.value && enabled.value)
}
