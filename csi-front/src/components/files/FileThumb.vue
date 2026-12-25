<template>
  <span ref="host" class="file-thumb" :class="'kind-' + kind">
    <img v-if="url" :src="url" alt="" />
    <el-icon v-else><component :is="kindIcons[kind] || 'Files'" /></el-icon>
    <span v-if="kind === 'video' && url" class="play"><el-icon><VideoPlay /></el-icon></span>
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
.play { display: grid; place-items: center; width: 38px; height: 38px; border-radius: 50%; color: white; background: #0f172a66; position: absolute; }
</style>
