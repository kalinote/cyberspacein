<template>
  <div class="preview-stage" :class="{ zoom, mobile }">
    <template v-if="source">
      <button v-if="isPicture" class="picture" type="button" :aria-label="zoom ? '适应窗口' : '查看原始大小'" @click="zoom = !zoom">
        <img :src="source" :alt="fileName(item)" @error="onError" />
      </button>
      <component v-else :is="kind" ref="player" :src="source" controls playsinline autoplay
        controlslist="nodownload" @error="onError" @loadedmetadata="resume" />
    </template>
    <section v-else>
      <FileThumb v-if="item.poster_id && !error" class="poster" :item="item" />
      <el-icon v-else><component :is="kindIcons[kind] || 'Files'" /></el-icon>
      <strong>{{ label }}</strong>
      <small>{{ formatBytes(item.file.size) }} · {{ item.file.mime_type || '类型未知' }}</small>
      <button v-if="available && !busy" class="launch" type="button" @click="open">
        <el-icon><component :is="error ? 'RefreshRight' : 'VideoPlay'" /></el-icon>
        {{ error ? '重新加载' : kind === 'document' ? '查看 PDF 首页' : kind === 'image' ? '查看图片' : '播放' + fileKinds[kind] }}
      </button>
    </section>
    <span v-if="source && kind === 'document'" class="first-page">仅预览第一页</span>
    <span v-if="item.file.is_orphan && (!source || isPicture)" class="orphan">游离文件</span>
    <button v-if="source && isPicture" type="button" class="zoom" @click="zoom = !zoom">
      <el-icon><component :is="zoom ? 'ZoomOut' : 'ZoomIn'" /></el-icon>{{ zoom ? '适应窗口' : '原始大小' }}
    </button>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import FileThumb from './FileThumb.vue'
import { fileApi, mediaPath, readImage } from '@/api/files'
import { fileName, fileLabels, fileKinds, formatBytes, kindIcons } from '@/utils/files'

const props = defineProps({ item: { type: Object, required: true }, mobile: Boolean, activated: Boolean })
const kind = computed(() => props.item.file.file_type)
const isPicture = computed(() => kind.value === 'image' || kind.value === 'document')
const source = ref('')
const player = ref(null)
const error = ref('')
const busy = ref(false)
const zoom = ref(false)
const available = computed(() => props.item.actions.includes('preview'))
const label = computed(() => error.value || (busy.value ? '正在加载预览' :
  props.item.file.status !== 'available' ? fileLabels[props.item.file.status] :
    available.value ? fileName(props.item) : '此文件暂不可预览'))
const controller = new AbortController()
let playback = 0
let expires = 0
let refreshing = false

/** """媒体按用户操作获取票据。切换文件时忽略前一次的异步回应。""" */
async function open() {
  if (!available.value || busy.value) return
  busy.value = true
  error.value = ''
  const id = props.item.reference.id
  try {
    if (isPicture.value) {
      const url = await readImage(id, 'preview', controller.signal)
      if (controller.signal.aborted) URL.revokeObjectURL(url)
      else source.value = url
    } else {
      const { data } = await fileApi.access(id, 'preview')
      if (controller.signal.aborted) return
      expires = Date.parse(data.expires_at)
      source.value = mediaPath(id, 'preview')
    }
  } catch { error.value = '暂时无法加载此文件' }
  finally { busy.value = false }
}

/** """票据到期后续取一次，其他异常保留手动重试入口。""" */
async function onError() {
  playback = player.value?.currentTime || 0
  if (source.value.startsWith('blob:')) URL.revokeObjectURL(source.value)
  source.value = ''
  if (!refreshing && expires && Date.now() >= expires - 5000) {
    refreshing = true
    await open()
  } else {
    error.value = '预览不可用，请检查文件状态'
  }
}

/** """恢复位置时限制在当前媒体的实际范围内。""" */
function resume() {
  if (playback && player.value) player.value.currentTime = Math.min(playback, player.value.duration || playback)
  refreshing = false
}

onMounted(() => {
  if (props.activated || (kind.value === 'image' && props.item.file.size <= 12 * 1024 ** 2)) open()
})
onBeforeUnmount(() => {
  controller.abort()
  player.value?.pause()
  if (source.value.startsWith('blob:')) URL.revokeObjectURL(source.value)
})
</script>

<style scoped>
.first-page { position: absolute; top: 12px; left: 12px; border-radius: 6px; padding: 4px 10px; font-size: 12px; background: #0f172acc; pointer-events: none; }
.preview-stage { min-width: 0; min-height: 0; flex: 1; position: relative; display: grid; grid-template-rows: minmax(0, 1fr); grid-template-columns: minmax(0, 1fr); place-items: center; background: #152135; color: white; overflow: hidden; }
.preview-stage.mobile { background: #080e18; }
.orphan { position: absolute; right: 14px; bottom: 14px; padding: 4px 8px; font-size: 12px; border-radius: 6px; color: #854205; background: #fff1c6; pointer-events: none; }
.orphan + button.zoom { right: auto; left: 14px; }
.picture { width: 100%; height: 100%; cursor: zoom-in; overflow: auto; }
.picture img { width: 100%; height: 100%; object-fit: contain; }
.zoom .picture { cursor: zoom-out; }
.zoom .picture img { width: auto; height: auto; max-width: none; margin: auto; }
video { width: 100%; height: 100%; }
audio { width: min(86%, 420px); }
section { display: grid; justify-items: center; gap: 10px; text-align: center; padding: 24px; width: 100%; }
.poster { width: min(60vw, 400px, 100%); height: min(32dvh, 260px); border-radius: 8px; background: #0b1423; }
.poster :deep(img) { object-fit: contain; }
.poster :deep(.play) { display: none; }
section>i { font-size: 48px; color: #8da6c7; margin-bottom: 6px; }
strong { font-size: 15px; font-weight: 500; overflow-wrap: anywhere; }
small { color: #9caec6; }
.launch,.zoom { cursor: pointer; display: inline-flex; align-items: center; gap: 7px; border-radius: 8px; background: #2563eb; padding: 10px 19px; margin-top: 12px; font-size: 14px; }
button.zoom { position: absolute; bottom: 14px; right: 14px; background: #071322c9; border: 1px solid #ffffff26; font-size: 12px; padding: 8px 12px; }
</style>
