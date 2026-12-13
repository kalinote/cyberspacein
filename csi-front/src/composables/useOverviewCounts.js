import { onActivated, onDeactivated, onMounted, ref } from 'vue'
import { hasPerm } from '@/utils/permissionKit'

/** 进入概览时独立刷新各项统计，未授权和请求失败均不显示为零。 */
export function useOverviewCounts(sources) {
  const counts = ref({})
  let active = false
  let generation = 0

  /** 同时兼容分页响应和汇总接口。 */
  function refresh(force = false) {
    if (active && !force) return
    active = true
    const id = ++generation
    counts.value = {}
    for (const { permission, fetch, fields } of sources) {
      if (!hasPerm(permission)) continue
      fetch().then(response => {
        if (id !== generation) return
        const data = response.data ?? response
        for (const [key, field] of Object.entries(fields)) {
          if (Number.isFinite(data[field])) counts.value[key] = data[field]
        }
      }).catch(() => { /* 由请求层展示错误，保留缺省值。 */ })
    }
  }
  onMounted(refresh)
  onActivated(refresh)
  onDeactivated(() => { active = false; generation++ })
  return { counts, refresh }
}
