<template>
  <el-dialog v-if="current" :model-value="true" :fullscreen="mobile" :width="mobile ? undefined : 'min(940px, 90vw)'"
    :title="title" :show-close="!mobile" class="message-media-dialog" append-to-body destroy-on-close @close="close">
    <div class="media-viewer" :class="{ mobile }">
      <header v-if="mobile">
        <button aria-label="返回消息" @click="close"><Icon icon="mdi:arrow-left"/></button>
        <span>{{ title }}</span>
        <button aria-label="文件操作" @click="menu = true"><Icon icon="mdi:dots-horizontal"/></button>
      </header>
      <div class="viewer-content" @touchstart.passive="start" @touchend.passive="swipe">
        <FilePreview :key="current.reference.id" :item="current" :mobile="mobile" activated />
      </div>
      <footer>
        <div v-if="album.length > 1" class="paging">
          <button :disabled="!index" aria-label="上一项" @click="move(-1)"><Icon icon="mdi:chevron-left"/></button>
          <span>{{ index + 1 }} / {{ album.length }}</span>
          <button :disabled="index === album.length - 1" aria-label="下一项" @click="move(1)"><Icon icon="mdi:chevron-right"/></button>
        </div>
        <span v-else>{{ formatBytes(current.file.size) }}</span>
        <component :is="mobile ? MobileSheet : 'div'" v-model="menu" title="文件操作">
          <div class="viewer-actions" :class="{ phone: mobile }">
            <router-link :to="'/files/' + current.file.id" @click="close"><Icon icon="mdi:file-search-outline"/>查看文件详情</router-link>
            <el-button v-if="current.actions.includes('download')" type="primary" :loading="saving" @click="download">下载原件</el-button>
          </div>
        </component>
      </footer>
    </div>
  </el-dialog>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { Icon } from '@iconify/vue'
import { ElMessage } from 'element-plus'
import FilePreview from '@/components/files/FilePreview.vue'
import MobileSheet from '@/components/mobile/MobileSheet.vue'
import { downloadFile } from '@/api/files'
import { formatBytes, fileName } from '@/utils/files'
import { messageAlbums, messageKindLabel } from '@/utils/message'

const props = defineProps({ items: Array, rows: Array, mobile: Boolean })
const active = ref(''), menu = ref(false), saving = ref(false)
const current = computed(() => props.items.find(item => item.reference.id === active.value && item.file && !item.blocked))
const title = computed(() => {
  const item = current.value
  if (!item) return ''
  const ref = item.reference
  return ref.name || (ref.message_id ? messageKindLabel(ref.type) + ' · #' + ref.message_id : fileName(item))
})
const album = computed(() => {
  if (!current.value) return []
  const owner = current.value.reference.owner_id
  const group = messageAlbums(props.rows).get(owner)
  return (group || props.rows.filter(row => row.uuid === owner))
    .sort((a, b) => a.sequence - b.sequence)
    .flatMap(row => props.items.filter(item => item.reference.owner_id === row.uuid && item.file && !item.blocked))
})
const index = computed(() => album.value.indexOf(current.value))
const close = () => { active.value = ''; menu.value = false }
const move = offset => { active.value = album.value[index.value + offset]?.reference.id || active.value }
let touch
const start = event => { touch = event.touches.length === 1 ? event.touches[0] : null }

/** """仅在图片上横向滑动切换当前相册，避免抢占播放器的拖动手势。""" */
function swipe(event) {
  if (!touch || !props.mobile || current.value?.file.file_type !== 'image' || event.target.closest('.zoom')) return
  const point = event.changedTouches[0]
  const delta = point.clientX - touch.clientX
  if (Math.abs(delta) > Math.max(54, Math.abs(point.clientY - touch.clientY) * 1.6)) move(delta < 0 ? 1 : -1)
  touch = null
}

/** """每次下载都申请当前引用的独立下载授权。""" */
async function download() {
  if (saving.value || !current.value?.actions.includes('download')) return
  saving.value = true
  try {
    await downloadFile(current.value)
    menu.value = false
  } catch { ElMessage.error('下载不可用，请检查权限或文件状态') }
  finally { saving.value = false }
}

watch(current, item => { if (!item) close() })
defineExpose({ open: item => { active.value = item.reference.id } })
</script>

<style scoped>
.media-viewer { display:flex; flex-direction:column; gap:12px; height:min(72dvh,760px); min-width:0 }
.viewer-content { display:flex; flex:1; min-height:0; min-width:0; overflow:hidden; border-radius:10px }
header,footer,.paging,.viewer-actions,.viewer-actions a,button { display:flex; align-items:center; gap:10px }
header,footer { justify-content:space-between }
header span { flex:1; overflow:hidden; text-overflow:ellipsis; white-space:nowrap }
header button,.paging button { cursor:pointer; justify-content:center; font-size:23px; min-height:40px; min-width:40px }
button:disabled { opacity:.4 }
.viewer-actions a { color:#2563eb; min-height:44px; justify-content:center }
.viewer-actions.phone { flex-direction:column; justify-content:stretch; padding:10px }
.phone>* { min-height:46px; width:100% }
.mobile { background:#080e18; color:#fff; height:100%; padding-top:env(safe-area-inset-top); padding-bottom:env(safe-area-inset-bottom); gap:0 }
.mobile header,.mobile footer { min-height:52px; padding:4px 12px; font-size:15px }
.mobile footer { justify-content:center }
.mobile button { min-height:44px; min-width:44px }
.mobile .viewer-content { border-radius:0 }
:global(.message-media-dialog.is-fullscreen.el-dialog) {
  margin:0; padding:0; max-width:100%; height:var(--mobile-viewport-height,100dvh); max-height:100%;
  display:flex; flex-direction:column; border-radius:0; background:#080e18
}
:global(.message-media-dialog.is-fullscreen .el-dialog__body) { flex:1; min-height:0; overflow:hidden }
:global(.message-media-dialog.is-fullscreen .el-dialog__header) { display:none }
:global(.message-media-dialog .el-dialog__title) { overflow-wrap:anywhere }
</style>
