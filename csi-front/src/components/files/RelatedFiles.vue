<template>
  <section v-if="visible.length || busy || failed" class="related-files" :class="{ compact, mobile: isMobile }" aria-label="相关文件">
    <button v-if="compact" type="button" class="files-entry" :aria-expanded="opened" @click.stop="opened = !opened">
      <Icon icon="mdi:paperclip" />{{ label }}<span v-if="visible.length">{{ visible.length }}</span>
      <Icon :icon="opened ? 'mdi:chevron-up' : 'mdi:chevron-down'" />
    </button>
    <template v-if="!compact || opened">
      <header v-if="!compact"><h3>相关文件</h3><span>{{ visible.length }} 处</span></header>
      <p v-if="failed" class="helper" role="status">文件目录暂不可用 <button type="button" @click="$emit('retry')">重试</button></p>
      <p v-else-if="busy && !visible.length" class="helper" role="status">正在核对引用…</p>
      <template v-else>
        <p v-if="!compact" class="helper">{{ available }} 处已可用 · 同一文件出现在多处时分别列出</p>
        <div class="positions">
          <article v-for="item in visible.slice(0, limit)" :key="item.reference.id">
            <button type="button" :disabled="!item.file || item.blocked" class="entry" @click.stop="choose(item)">
              <span class="symbol">
                <img v-if="item.url && item.file?.file_type === 'image' && item.file.size < 2000000"
                  :src="item.url" loading="lazy" referrerpolicy="no-referrer" alt="" />
                <Icon v-else :icon="icons[item.file?.file_type || item.reference.type] || 'mdi:file-outline'" />
              </span>
              <span class="caption">
                <strong>{{ item.reference.name || ((roles[item.reference.role] || '附件') + ' ' + (item.reference.position + 1)) }}</strong>
                <small>{{ item.file ? [fileKinds[item.file.file_type], formatBytes(item.file.size), fileLabels[item.file.status]].filter(Boolean).join(' · ') : archiveLabels[item.reference.archive_status] || '待核对' }}</small>
              </span>
              <Icon v-if="item.file && !item.blocked" icon="mdi:chevron-right" />
            </button>
            <button v-if="allowDetach && item.edit_version" class="detach" type="button" title="移除这处图片引用"
              aria-label="移除这处图片引用" :disabled="saving" @click.stop="remove(item)"><Icon icon="mdi:link-variant-off" /></button>
          </article>
        </div>
        <button v-if="limit < visible.length" type="button" class="more" @click="limit += 20">再显示 {{ Math.min(20, visible.length - limit) }} 项</button>
      </template>
    </template>
    <component :is="isMobile ? MobileSheet : ElDialog" v-if="selected" :model-value="true"
      :title="fileName(selected)" :width="isMobile ? undefined : 'min(780px, 88vw)'" append-to-body
      destroy-on-close @update:model-value="!$event && (picked = '')">
      <div class="related-preview" :class="{ phone: isMobile }">
        <FilePreview :key="selected.reference.id" :item="selected" :mobile="isMobile" />
        <div class="controls">
          <router-link :to="'/files/' + selected.file.id" @click="picked = ''"><Icon icon="mdi:file-search-outline" />查看文件详情</router-link>
          <el-button v-if="selected.actions.includes('download')" type="primary" :loading="saving" @click="download">下载原件</el-button>
        </div>
      </div>
    </component>
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { Icon } from '@iconify/vue'
import { ElDialog, ElMessage, ElMessageBox } from 'element-plus'
import MobileSheet from '@/components/mobile/MobileSheet.vue'
import { useMobileViewport } from '@/composables/useMobileViewport'
import { fileApi, downloadFile } from '@/api/files'
import { archiveLabels, fileKinds, fileLabels, fileName, formatBytes, roles } from '@/utils/files'
import FilePreview from './FilePreview.vue'

const props = defineProps({
  items: { type: Array, required: true }, compact: Boolean, busy: Boolean, failed: Boolean,
  allowDetach: Boolean, label: { type: String, default: '相关文件' }
})
const emit = defineEmits(['retry', 'changed'])
const icons = { image: 'mdi:image-outline', video: 'mdi:movie-open-outline', audio: 'mdi:music-note-outline', archive: 'mdi:folder-zip-outline', snapshot: 'mdi:web' }
const { isMobile } = useMobileViewport()
const opened = ref(false), picked = ref(''), saving = ref(false), limit = ref(20)
const visible = computed(() => props.items.filter(item => item.file || ['metadata_only', 'failed', 'restricted'].includes(item.reference.archive_status)))
const available = computed(() => visible.value.filter(item => item.file?.status === 'available').length)
const selected = computed(() => visible.value.find(item => item.reference.id === picked.value && item.file && !item.blocked))
watch(() => props.items[0]?.reference.owner_id, () => {
  picked.value = ''
  limit.value = 20
  opened.value = false
})

/** """保留阅读位置，在当前工作台预览明确选择的文件。""" */
function choose(item) {
  if (item.file && !item.blocked) picked.value = item.reference.id
}

/** """每次下载重新向后端核对用途和原始来源。""" */
async function download() {
  saving.value = true
  try {
    await downloadFile(selected.value)
  } catch {
    ElMessage.error('文件暂不可下载，请重新核对访问权限')
  } finally {
    saving.value = false
  }
}

/** """只通过原正文修订入口移除选中的位置，冲突时不覆盖其他人的编辑。""" */
async function remove(item) {
  try {
    await ElMessageBox.confirm('将保存一版移除该图片的新修订。文件原件、原始采集内容和其他引用均会保留。', '移除这处图片引用', {
      confirmButtonText: '移除引用', cancelButtonText: '取消', type: 'warning', customClass: 'touch-confirm'
    })
    if (!props.allowDetach || !visible.value.includes(item)) return
    saving.value = true
    const result = await fileApi.detach(item.reference.id, item.edit_version)
    if (result.code === 0) {
      emit('changed')
      ElMessage.success('已保存正文修订')
    }
  } catch {
    // 取消不操作，业务错误由统一请求层提示。
  } finally {
    saving.value = false
  }
}
</script>

<style scoped>
.related-files { color:#243347; min-width:0; background:white; }
.related-files:not(.compact) { height:100%; overflow:auto; padding:18px 16px; }
header,article,.entry,.files-entry,.controls,.controls a { display:flex; align-items:center; }
header,.controls { justify-content:space-between; gap:12px; }
header h3 { font-size:17px; font-weight:650; margin:0; }
header span,.files-entry span { background:#ebf3ff; color:#245fbd; border-radius:20px; padding:2px 8px; font-size:12px; }
.helper { font-size:12px; line-height:1.7; color:#657185; margin:8px 0 12px; }
.helper button,.more,.controls a,.files-entry { color:#245fc5; }
.files-entry,.entry,.detach,.more { cursor:pointer; }
.files-entry { gap:5px; font-size:13px; min-height:36px; font-weight:500; }
article { border-bottom:1px solid #eef1f5; min-width:0; }
.entry { flex:1; min-width:0; gap:11px; padding:12px 2px; text-align:left; }
.entry:not(:disabled):hover { background:#f5f9ff; }
.entry:disabled { opacity:.8; cursor:default; }
.symbol { flex:none; width:44px; height:44px; color:#4c71ac; background:#eff5ff; border-radius:9px; font-size:22px; display:grid; place-items:center; overflow:hidden; }
.symbol img { height:44px; width:44px; object-fit:cover; }
.caption { min-width:0; flex:1; }
.caption strong,.caption small { display:block; overflow:hidden; white-space:nowrap; text-overflow:ellipsis; }
.caption strong { color:#233448; font-size:14px; font-weight:550; }
.caption small { color:#657185; margin-top:3px; font-size:12px; }
.detach { padding:10px; color:#52657c; }
.detach:hover { color:#b91c1c; }
.more { width:100%; min-height:42px; font-size:13px; }
.mobile .entry,.mobile .files-entry,.mobile .detach { min-height:44px; }
.mobile .symbol { height:48px; width:48px; border-radius:12px; }
.mobile .caption strong { font-size:15px; }
.related-preview { display:flex; flex-direction:column; gap:14px; min-width:0; height:min(68vh,620px); }
.related-preview.phone { height:58dvh; }
.controls a { gap:6px; min-height:42px; font-size:14px; }
</style>
