<template>
  <div>
    <button type="button" class="flex items-center text-blue-700 text-sm gap-1 py-2 break-all" @click="read(0)">
      <Icon icon="mdi:paperclip" /> 阅读附件 {{ artifactId.slice(0, 10) }}
    </button>
    <el-dialog v-model="visible" append-to-body title="分析附件" width="min(720px, 94vw)" @closed="discard">
      <p v-if="error" class="text-amber-800" role="alert">{{ error }}</p>
      <template v-if="page">
        <p class="text-xs text-slate-500 mb-3 break-all">SHA-256 · {{ page.sha256 }}</p>
        <pre ref="content" class="whitespace-pre-wrap break-all leading-6 max-h-[52dvh] overflow-auto">{{ page.content }}</pre>
      </template>
      <template #footer>
        <div class="flex items-center justify-between">
          <el-button :disabled="!page?.offset || loading" @click="read(Math.max(0, page.offset - 4096))">上一段</el-button>
          <span v-if="page">从第 {{ page.offset + 1 }} 字起</span>
          <el-button :disabled="page?.next_offset == null || loading" @click="read(page.next_offset)">下一段</el-button>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { nextTick, onBeforeUnmount, ref } from 'vue'
import { Icon } from '@iconify/vue'
import { agentApi } from '@/api/agent'

const props = defineProps({ artifactId: { type: String, required: true }, runId: { type: String, required: true } })
const visible = ref(false)
const content = ref(null)
const page = ref(null)
const error = ref('')
const loading = ref(false)
let generation = 0

function discard() {
  generation++
  page.value = null
  loading.value = false
  error.value = ''
}

async function read(offset) {
  if (loading.value) return
  loading.value = true
  error.value = ''
  visible.value = true
  const token = ++generation
  try {
    const { data } = await agentApi.getArtifact(props.artifactId, { run_id: props.runId, offset, limit: 4096 })
    if (generation !== token) return
    page.value = data
    await nextTick()
    if (content.value) content.value.scrollTop = 0
  } catch (e) {
    if (generation !== token) return
    page.value = null
    error.value = e.message || '附件已过期或无权读取'
  } finally {
    if (generation === token) loading.value = false
  }
}

onBeforeUnmount(discard)
</script>
