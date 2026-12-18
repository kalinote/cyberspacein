<template>
  <section v-if="canRead && sourceId" class="text-sm space-y-2">
    <button type="button" class="min-h-11 w-full rounded-lg bg-slate-50 text-blue-700" :aria-expanded="open" @click="toggle">
      {{ open ? '收起引用记录' : '查看引用此材料的调查报告' }}
    </button>
    <template v-if="open">
      <p v-if="error" class="text-amber-800">{{ error }}</p>
      <p v-else-if="!loading && total === 0" class="text-gray-500">暂无可见报告引用此材料</p>
      <router-link v-for="row in rows" :key="row._id" :to="taskLink(row.task_id, row._id)"
        class="block rounded-lg border border-slate-200 px-3 py-2 break-words">
        <b>{{ row.title }}</b>
        <span class="block text-xs mt-1" :class="row.checks?.length ? 'text-amber-700' : 'text-slate-500'">
          第 {{ row.revision }} 版 · {{ reportStates[row.status] }} {{ row.checks?.length ? ' · 需要复核' : '' }}
        </span>
      </router-link>
      <el-button v-if="loading || total > rows.length || error" text type="primary" :loading="loading" @click="more">{{ error ? '重试' : '加载更多' }}</el-button>
    </template>
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { agentApi } from '@/api/agent'
import { getAuthState } from '@/stores/auth'
import { safeMode } from '@/stores/safeMode'
import { hasPerm } from '@/utils/permissionKit'
import { PERM } from '@/utils/permissions'
import { taskLink, reportStates } from '@/utils/agent/investigation'

const props = defineProps({ sourceId: String, kind: String })
const open = ref(false)
const canRead = computed(() => hasPerm(PERM.pages.agent.analysis.access) && hasPerm(PERM.operations.agent.session.read)
  && hasPerm(PERM.operations.agent.report.read))
const rows = ref([])
const total = ref(0)
const error = ref('')
const loading = ref(false)
let generation = 0

function toggle() {
  generation++
  open.value = !open.value
  rows.value = []
  total.value = 0
  loading.value = false
  error.value = ''
  if (open.value) more()
}

async function more() {
  if (loading.value || !canRead.value) return
  const id = ++generation
  loading.value = true
  error.value = ''
  try {
    const { data } = await agentApi.getReports({ kind: props.kind, source_id: props.sourceId, page: 1 + Math.floor(rows.value.length / 50) })
    if (id !== generation) return
    rows.value.push(...data.items)
    total.value = data.total
  } catch (e) {
    if (id === generation) error.value = e.message || '查询失败'
  } finally {
    if (id === generation) loading.value = false
  }
}

watch([() => props.sourceId, () => props.kind, canRead, safeMode, () => getAuthState().sessionId], () => {
  if (open.value) toggle()
})
</script>
