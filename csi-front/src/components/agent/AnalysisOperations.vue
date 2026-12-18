<template>
  <details v-if="runId && agentId && sessionId" class="receipts text-sm" @toggle="toggle">
    <summary class="cursor-pointer" :class="needsReview ? 'text-amber-800' : 'text-blue-700'">
      {{ needsReview ? '待核对的写入与操作记录' : '查看操作记录' }}
    </summary>
    <p v-if="needsReview" class="text-amber-800 text-xs py-2">请按操作编号核对业务记录。确认前请勿再次提交相同变更。</p>
    <p v-if="error" class="text-red-700" role="alert">{{ error }}</p>
    <p v-else-if="!rows.length && !loading" class="text-xs text-slate-500">本轮暂无写入记录</p>
    <ul v-if="rows.length">
      <li v-for="(item, index) in rows" :key="item.operation_id || index" class="border-t border-slate-100 py-2 text-xs">
        <div class="flex items-center gap-2 flex-wrap">
          <span>{{ toolNames[item.tool_name] || item.tool_name }}</span>
          <span :class="item.status === 'succeeded' ? 'text-emerald-700' : 'text-amber-800'">
            {{ labels[item.outcome] || labels[item.status] || item.status }}
          </span>
          <span v-if="item.reconciled_at">已通过业务记录核实</span>
          <span v-if="item.revision != null">版本 {{ item.revision }}</span>
        </div>
        <code v-if="item.operation_id" class="block mt-1 select-all">{{ item.operation_id }}</code>
        <time v-if="item.started_at" class="text-slate-500">{{ formatDateTime(item.started_at) }}</time>
      </li>
    </ul>
    <el-button v-if="loading || more || error" text type="primary" :loading="loading" @click="load">
      {{ error ? '重试' : '加载更多操作' }}
    </el-button>
  </details>
</template>

<script setup>
import { ref, watch } from 'vue'
import { agentApi } from '@/api/agent'
import { formatDateTime } from '@/utils/action'

const props = defineProps({ runId: String, agentId: String, sessionId: String, needsReview: Boolean })
const toolNames = {
  modify_entity: '实体修改', wiki_edit: 'Wiki 编辑', wiki_create: 'Wiki 创建',
  evidence_save: '证据链编辑', evidence_create: '证据链创建', evidence_delete: '证据链移除',
  submit_task_result: '提交成果', write_todos: '更新待办', notify_user: '发送通知',
}
const labels = {
  unknown: '待核对', succeeded: '已完成', success: '已完成', failed: '失败', claimed: '处理中',
  rejected: '已拒绝', conflict: '版本冲突',
}
const rows = ref([])
const loading = ref(false)
const error = ref('')
const more = ref(false)
let page = 1
let generation = 0
let open = false

async function load() {
  if (loading.value || !open || !props.runId) return
  const current = ++generation
  loading.value = true
  error.value = ''
  try {
    const result = await agentApi.getRun(props.runId, {
      agent_id: props.agentId, session_id: props.sessionId, include_receipts: true, receipt_page: page,
    })
    if (current !== generation) return
    if (result?.code !== 0 || !Array.isArray(result.data?.receipts)) throw new Error('无法读取操作记录')
    rows.value.push(...result.data.receipts)
    more.value = Boolean(result.data.more_receipts)
    page++
  } catch {
    if (current === generation) {
      rows.value = []
      page = 1
      error.value = '操作记录不可用，请刷新权限后重试'
    }
  } finally {
    if (current === generation) loading.value = false
  }
}

function refresh() {
  generation++
  rows.value = []
  error.value = ''
  more.value = false
  loading.value = false
  page = 1
  if (open) load()
}

function toggle(event) {
  open = event.target.open
  refresh()
}

watch(() => [props.runId, props.sessionId, props.needsReview], refresh)
</script>

<style scoped>
.receipts { overflow-wrap: anywhere; }
summary { padding: 6px 0; }
@media (max-width: 767px) {
  summary { padding: 12px 0; min-height: 44px; }
  li { line-height: 1.8; }
}
</style>
