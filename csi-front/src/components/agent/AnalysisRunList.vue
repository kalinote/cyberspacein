<template>
  <section>
    <h2 class="font-semibold mb-3">运行历史</h2>
    <p v-if="!runs.length" class="text-sm text-slate-500">等待生成运行记录</p>
    <div v-for="(run, i) in runs" :key="run._id" class="run">
      <div class="flex items-center flex-wrap gap-2">
        <el-tag :type="getAgentSessionStatusTagType(run.status)" size="small">{{ getAgentSessionStatusLabel(run.status) }}</el-tag>
        <span v-if="run.result?.task_outcome">{{ taskOutcomes[run.result.task_outcome] }}</span>
      </div>
      <p class="text-xs text-slate-500">{{ formatDateTime(run.created_at) }} · 第 {{ run.generation }} 轮</p>
      <p v-if="run.waiting_since" class="text-amber-800">自 {{ formatDateTime(run.waiting_since) }} 起等待处理</p>
      <router-link class="text-blue-700 inline-block py-1" :to="sessionLink(run)">
        {{ run.status === 'awaiting_approval' ? '查看审批请求' : '进度与会话' }} →
      </router-link>
      <AnalysisOperations :run-id="run._id" :agent-id="run.agent_id" :session-id="run.session_id"
                          :needs-review="run.result?.task_outcome === 'needs_review'" />
      <details>
        <summary class="cursor-pointer text-slate-600">{{ run.snapshot?.model || '暂无快照' }} · 用量与版本</summary>
        <dl class="text-xs">
          <dt>运行编号</dt><dd>{{ run._id }}</dd>
          <template v-if="run.previous_run_id"><dt>前序运行</dt><dd>{{ run.previous_run_id }}</dd></template>
          <dt>首次执行</dt><dd>{{ run.started_at ? formatDateTime(run.started_at) : '尚未开始' }}</dd>
          <dt>结束</dt><dd>{{ run.finished_at ? formatDateTime(run.finished_at) : '尚未结束' }}</dd>
          <dt>恢复 / 累计等待</dt><dd>{{ run.resume_count || 0 }} 次 / {{ Math.round(run.waiting_seconds || 0) }} 秒</dd>
          <template v-for="[field, label] in budgetFields" :key="field">
            <dt>{{ label }}</dt><dd>{{ run.budget?.used?.[field] ?? '未计量' }} / {{ run.budget?.limits?.[field] ?? '未指定' }}</dd>
          </template>
          <template v-if="run.snapshot?.sha256">
            <dt>输入快照 SHA-256</dt><dd>{{ run.snapshot.sha256 }}</dd>
            <dt>来源版本</dt><dd>{{ run.source?.version || '无' }}</dd>
            <dt>相较前序运行</dt><dd>{{ changes(run, runs[i + 1]) }}</dd>
          </template>
        </dl>
        <p v-if="run.budget?.billing_uncertain" class="text-amber-700">部分费用未能计量</p>
      </details>
    </div>
    <el-button v-if="more" text type="primary" :loading="loading" @click="emit('more')">加载较早运行</el-button>
  </section>
</template>

<script setup>
import { formatDateTime } from '@/utils/action'
import AnalysisOperations from './AnalysisOperations.vue'
import { budgetFields, taskOutcomes, sessionLink } from '@/utils/agent/investigation'
import { getAgentSessionStatusLabel, getAgentSessionStatusTagType } from '@/utils/agent/sessionStatus'

const props = defineProps({ runs: { type: Array, required: true }, more: Boolean, loading: Boolean })
const emit = defineEmits(['more'])

function changes(run, previous) {
  const before = run.previous_run_id ? props.runs.find(item => item._id === run.previous_run_id) : previous
  if (!before?.snapshot?.sha256) return '无可比较快照'
  const names = { model: '模型', provider: '提供商', model_config_id: '模型配置', agent_hash: '引擎',
    prompt_hash: '提示词', skills_hash: '技能', tools_hash: '内置工具', effective_tools_hash: '可用工具', source_hash: '来源',
    memory_hash: '记忆', input_hash: '输入' }
  const changed = Object.keys(names).filter(key => run.snapshot[key] !== before.snapshot[key])
  return changed.length ? changed.map(key => names[key]).join('、') + '已变化' : '已记录的参数相同'
}
</script>

<style scoped>
.run { font-size: 14px; line-height: 1.8; padding: 12px 0; border-top: 1px solid #e2e8f0; overflow-wrap: anywhere; }
dt { margin-top: 6px; color: #64748b; }
dd { line-height: 1.5; }
@media (max-width: 767px) { .run a, summary { line-height: 44px; } }
</style>
