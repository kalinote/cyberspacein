<template>
  <span ref="host" class="file-thumb" :class="'kind-' + kind">
    <img v-if="url" :src="url" alt="" />
    <el-icon v-else><component :is="kindIcons[kind] || 'Files'" /></el-icon>
    <span v-if="kind === 'video' && url" class="play"><el-icon><VideoPlay /></el-icon></span>
    <span v-if="item.file?.is_orphan" class="orphan" title="尚无生效的业务引用">游离</span>
  </span>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { readImage } from '@/api/files'
import { kindIcons } from '@/utils/files'

const props = defineProps({ item: { type: Object, required: true } })
const kind = computed(() => props.item.file?.file_type || props.item.reference.type || 'other')
const endpoint = computed(() => props.item.actions.includes('thumbnail')
  ? props.item.reference.id : props.item.poster_id)
const url = ref('')
const host = ref(null)
const visible = ref(false)
let observer
onMounted(() => {
  observer = new IntersectionObserver(entries => { visible.value = entries[0].isIntersecting }, { rootMargin: '90px' })
  observer.observe(host.value)
})
onBeforeUnmount(() => observer?.disconnect())
watch([visible, endpoint], async ([shown, id], _, cleanup) => {
  if (!id || !shown) return
  const controller = new AbortController()
  cleanup(() => {
    controller.abort()
    if (url.value) URL.revokeObjectURL(url.value)
    url.value = ''
  })
  try {
    const blob = await readImage(id, 'thumbnail', controller.signal)
    if (controller.signal.aborted) URL.revokeObjectURL(blob)
    else url.value = blob
  } catch { /* 缺图时保留原有类型图标。 */ }
})
</script>

<style scoped>
.file-thumb { display: grid; place-items: center; position: relative; background: #f0f4fa; color: #7690b0; overflow: hidden; font-size: 30px; }
.file-thumb img { width: 100%; height: 100%; object-fit: cover; position: absolute; inset: 0; }
.kind-video { background: #edf0fc; color: #687cc5; }
.kind-image { background: #eaf3fc; color: #588fd1; }
.kind-audio { background: #ecf9f4; color: #32977c; }
.kind-document { background: #fff2ec; color: #d57b4b; }
.orphan { position: absolute; right: 5px; bottom: 5px; padding: 2px 6px; border-radius: 5px; color: #854205; background: #fff1c6; box-shadow: 0 0 0 1px #ce850f4d, 0 1px 4px #172b4726; font: 600 12px/16px sans-serif; }
.file-rows .orphan { right: 2px; bottom: 2px; font-size: 10px; line-height: 13px; padding: 1px 3px; }
.play { display: grid; place-items: center; width: 38px; height: 38px; border-radius: 50%; color: white; background: #0f172a66; position: absolute; }
</style>
