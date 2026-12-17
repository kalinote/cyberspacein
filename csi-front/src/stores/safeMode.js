import { computed, readonly, ref, watch } from 'vue'
import { getAuthState } from '@/stores/auth'

const auth = getAuthState()
const storageKey = computed(() => auth.accessToken && auth.user?.uuid
  ? `csi_safe_mode:${auth.user.uuid}`
  : null)
const enabled = ref(false)
export const safeMode = readonly(enabled)

/** """登录、更换账号或恢复历史页面时读取当前账号的偏好。""" */
function syncSafeMode() {
  try {
    enabled.value = Boolean(storageKey.value && localStorage.getItem(storageKey.value) === '1')
  } catch {
    if (!storageKey.value) enabled.value = false
  }
}

watch(storageKey, syncSafeMode, { immediate: true, flush: 'sync' })
window.addEventListener('storage', event => {
  if (event.key === storageKey.value || event.key === null) syncSafeMode()
})
window.addEventListener('pageshow', event => {
  if (event.persisted) syncSafeMode()
})

/** """切换当前账号的安全模式，存储不可用时仍在本页生效。""" */
export function toggleSafeMode() {
  enabled.value = !enabled.value
  if (!storageKey.value) return
  try {
    localStorage.setItem(storageKey.value, enabled.value ? '1' : '0')
  } catch { /* 当前标签页继续使用内存中的偏好。 */ }
}
