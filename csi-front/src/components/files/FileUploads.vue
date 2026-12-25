<template>
  <section class="personal-files">
    <p v-if="failure" role="alert">{{ failure }} <button type="button" @click="reload">重试</button></p>
    <template v-else-if="state">
      <div class="quota"><strong>个人文件区</strong>
        <span>{{ formatBytes(state.used) }} / {{ formatBytes(state.quota) }}</span>
      </div>
      <el-progress :percentage="Math.min(100, Math.round(100 * (state.used + state.reserved) / state.quota))" :show-text="false" />
      <small>单个文件最多 {{ formatBytes(state.max_bytes) }}，仅本人可见。支持常用图片、影音、PDF、ZIP 与纯文本。</small>
      <label class="pick" @dragover.prevent @drop.prevent="add($event.dataTransfer.files)">
        <input type="file" multiple aria-label="选择文件" @change="add($event.target.files); $event.target.value = ''" />
        <el-icon><UploadFilled /></el-icon><strong>{{ mobile ? '从设备选择文件' : '点击选择或拖入文件' }}</strong>
      </label>
      <article v-for="task in tasks" :key="task.request">
        <div><strong>{{ task.file.name }}</strong><small>{{ task.status }} · {{ formatBytes(task.file.size) }}</small></div>
        <button v-if="task.retry" type="button" @click="start(task)">重试</button>
        <button v-if="task.id && !task.done && !task.completing" type="button" @click="cancel(task)">取消</button>
        <button v-if="task.fileId" type="button" @click="$emit('open', task.fileId)">查看</button>
      </article>
      <details v-if="state.items.length">
        <summary>近期上传</summary>
        <article v-for="row in state.items" :key="row.id">
          <div><strong>{{ row.name }}</strong><small>{{ states[row.status] }} · {{ fileTime(row.created_at) }}</small></div>
          <label class="resume" v-if="row.can_retry && ['pending', 'receiving'].includes(row.status)">
            重新选择
            <input type="file" :aria-label="'继续上传 ' + row.name" @change="resume(row, $event.target.files[0]); $event.target.value = ''" />
          </label>
          <button v-if="row.can_retry && ['staged', 'publishing'].includes(row.status)" type="button" @click="finish(row.id)">完成校验</button>
          <button v-if="row.file_id" type="button" @click="$emit('open', row.file_id)">查看</button>
          <button v-if="['pending','receiving','staged'].includes(row.status)" type="button" @click="cancel(row)">取消</button>
        </article>
      </details>
    </template>
    <p v-else>正在读取个人配额…</p>
  </section>
</template>

<script setup>
import { onMounted, onBeforeUnmount, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { fileApi } from '@/api/files'
import { fileTime, formatBytes } from '@/utils/files'

defineProps({ mobile: Boolean })
const emit = defineEmits(['changed', 'open'])
const tasks = ref([])
const failure = ref('')
const state = ref(null)
const states = { pending: '待上传', receiving: '上传中', staged: '待校验', publishing: '校验中',
  succeeded: '已完成', expired: '已过期', cancelled: '已取消', rejected: '空间不足或任务已满' }
let version = 0

/** """刷新配额并保留尚未完成的服务器任务。""" */
async function reload() {
  const n = ++version
  failure.value = ''
  try {
    const { data } = await fileApi.uploads()
    if (n === version) state.value = data
  } catch { if (n === version) failure.value = '个人文件区暂不可用' }
}

/** """依次接收文件，控制移动端并发和上传内存。""" */
async function add(list) {
  for (const file of Array.from(list)) {
    const request = Array.from(crypto.getRandomValues(new Uint8Array(16)), v => v.toString(16).padStart(2, '0')).join('')
    tasks.value.unshift({ request, file, status: '准备上传' })
    if (!file.size || file.size > state.value.max_bytes) {
      tasks.value[0].status = '文件大小不符合要求'
      continue
    }
    await start(tasks.value[0])
  }
}

/** """恢复未完成的意图，重新选择同名同大小文件后复用原编号。""" */
function resume(row, file) {
  if (!file) return
  if (file.size !== row.size || file.name !== row.name) return ElMessage.warning('请选择原来的文件')
  const current = tasks.value.find(task => task.id === row.id)
  if (current && !current.retry) return
  if (!current) tasks.value.unshift({ request: row.id, id: row.id, file })
  start(current || tasks.value[0])
}

/** """重试时先查询已提交阶段，避免重复上传或多次登记。""" */
async function start(task) {
  const file = task.file
  task.retry = false
  task.controller = new AbortController()
  try {
    const { data } = task.id ? await fileApi.progress(task.id) : await fileApi.upload({
      name: file.name, mime_type: file.type, size: file.size, request_id: task.request
    })
    task.id = data.id
    if (['expired', 'rejected', 'cancelled'].includes(data.status)) {
      task.status = states[data.status]
      task.done = true
      return
    }
    if (['receiving', 'publishing'].includes(data.status) && !data.can_retry) {
      task.status = states[data.status] + '，稍后可刷新进度'
      task.retry = true
      return
    }
    if (['pending', 'receiving'].includes(data.status)) {
      task.status = '上传中'
      await fileApi.receive(data.id, file, event => {
        task.status = '上传 ' + Math.round(event.loaded / file.size * 100) + '%'
      }, task.controller.signal)
    }
    if (task.controller.signal.aborted) return
    task.completing = true
    task.status = '核对文件内容'
    const complete = data.status === 'succeeded' ? data : (await fileApi.complete(data.id)).data
    Object.assign(task, { fileId: complete.file_id, status: '已完成', done: true })
    emit('changed')
  } catch (error) {
    if (!task.controller.signal.aborted) {
      task.retry = true
      task.status = error.message || '上传失败'
    }
  } finally {
    task.completing = false
    await reload()
  }
}

/** """只撤销未完成意图，已完成对象不提供删除操作。""" */
async function cancel(task) {
  task.controller?.abort()
  try {
    await fileApi.cancel(task.id)
    Object.assign(task, { done: true, retry: false, status: '已取消' })
  } catch (error) { ElMessage.warning(error.message) }
  await reload()
}

/** """补交上次已传完字节的任务。""" */
async function finish(id) {
  try {
    await fileApi.complete(id)
    emit('changed')
    await reload()
  } catch (error) { ElMessage.warning(error.message) }
}

onMounted(() => {
  reload()
  window.addEventListener('focus', reload)
})
onBeforeUnmount(() => {
  window.removeEventListener('focus', reload)
  version++
})
</script>
<style scoped>
.personal-files { display: grid; gap: 12px; font-size: 14px; color: #273953; }
.quota,article { display: flex; align-items: center; gap: 10px; }
.quota { justify-content: space-between; }
small { color: #64748b; font-size: 12px; }
.pick { border: 1px dashed #9abbef; background: #f1f6ff; border-radius: 12px; min-height: 115px; cursor: pointer; display: grid; justify-items: center; align-content: center; color: #2563eb; gap: 6px; position: relative; }
.pick i { font-size: 29px; }
.pick input,.resume input { opacity: 0; position: absolute; width: 100%; height: 100%; inset: 0; cursor: pointer; }
.resume { color: #2462c6; position: relative; padding: 10px 0; }
.pick:focus-within,.resume:focus-within { outline: 2px solid #2563eb; }
article { border-top: 1px solid #edf0f4; padding: 8px 0; }
article div { flex: 1; min-width: 0; display: grid; gap: 3px; overflow-wrap: anywhere; }
button { color: #2462c6; cursor: pointer; min-height: 40px; }
summary { cursor: pointer; color: #64748b; padding-block: 6px; }
</style>
