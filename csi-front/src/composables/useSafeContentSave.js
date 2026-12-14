import { computed, ref } from 'vue'
import DOMPurify from 'dompurify'
import { ElMessage, ElMessageBox } from 'element-plus'

/** 在详情切换或保存期间继续输入时保留新草稿。 */
export function useSafeContentSave(api, uuid, record, draft) {
  const savingContent = ref(false)
  const safePreview = computed(() => DOMPurify.sanitize(draft.value, { USE_PROFILES: { html: true } }))
  /** 只将服务端确认的版本写回原详情。 */
  async function handleSaveSafeContent() {
    const current = record.value
    const id = uuid.value
    const content = draft.value
    if (savingContent.value || !current?.safe_content_version) return
    if (!content?.trim()) return ElMessage.warning('内容不能为空')
    savingContent.value = true
    try {
      await ElMessageBox.confirm('保存会过滤不支持的标签、样式和属性。原始采集内容将保留。', '保存安全内容', {
        customClass: 'touch-confirm', confirmButtonText: '保存修订', cancelButtonText: '取消'
      })
      if (current !== record.value || id !== uuid.value) return
      const { data } = await api.saveSafeContent(id, { content, version: current.safe_content_version })
      if (current !== record.value || id !== uuid.value) return
      Object.assign(current, data)
      if (draft.value === content) draft.value = data.safe_raw_content
      ElMessage.success(draft.value === data.safe_raw_content ? '安全内容已保存' : '已保存提交版本，后续修改尚未保存')
    } catch {
      // 取消或版本冲突时保留编辑器内容。
    } finally {
      savingContent.value = false
    }
  }
  return { savingContent, safePreview, handleSaveSafeContent }
}
