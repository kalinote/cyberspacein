<template>
  <div class="investigation">
    <Header />
    <FunctionalPageHeader :mobile="isMobile" title-prefix="调查" title-suffix="与报告"
      :subtitle="taskId ? '调查详情' : '查看调查进度、运行记录与报告'"
      :back-handler="taskId ? () => router.push(taskLink()) : undefined">
      <template v-if="taskId" #title>
        <h1 class="truncate text-2xl font-bold text-gray-900 mb-1" :title="task?.title">{{ task?.title || '调查详情' }}</h1>
      </template>
      <template #actions>
        <div class="heading">
          <div v-if="isMobile" class="min-w-0">
            <router-link class="text-sm text-blue-700" :to="taskId ? taskLink() : '/agent/sessions'">
              ← {{ taskId ? '调查与报告' : '分析会话' }}
            </router-link>
            <h1>{{ task?.title || (taskId ? '调查详情' : '调查与报告') }}</h1>
          </div>
          <div class="flex items-center gap-2 shrink-0">
            <button type="button" class="refresh" :disabled="loading" @click="load" aria-label="刷新">
              <el-icon :class="{ 'animate-spin': loading }"><Refresh /></el-icon>
            </button>
            <AgentStartButton v-if="!taskId && canStart" button-text="新建调查" compact element-primary
              formal-only :agent-options="agents" @started="openNewTask" />
            <el-button v-if="!isMobile && canRerun" type="primary" @click="rerunOpen = true">重新调查</el-button>
          </div>
        </div>
      </template>
    </FunctionalPageHeader>
    <main>
      <div v-if="!canRead" class="card">当前账号没有读取调查与会话的权限。</div>
      <div v-else-if="error" role="alert" class="card text-center">
        {{ error }} <el-button link type="primary" @click="load">重新读取</el-button>
      </div>
      <div v-else-if="loading" class="card"><el-skeleton :rows="5" animated /></div>
      <template v-else-if="!taskId">
        <div class="flex items-center justify-between mb-4">
          <span class="text-slate-500 text-sm">共 {{ total }} 项调查
            <button v-if="route.query.source_id && route.query.source_kind === source" type="button" class="text-blue-700 ml-2" @click="router.replace(taskLink())">取消来源限定</button>
          </span>
          <el-select v-model="source" clearable placeholder="全部来源" style="width:145px" @change="changePage(1)">
            <el-option v-for="(label, key) in sources" :key="key" :value="key" :label="label" />
          </el-select>
        </div>
        <div v-if="tasks.length" class="task-list">
          <router-link v-for="row in tasks" :key="row._id" class="card entry" :to="taskLink(row._id)">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <span class="text-xs text-slate-500">{{ sources[row.source.kind] }} · {{ formatDateTime(row.updated_at) }}</span>
              <el-tag :type="progressType(row.progress)" size="small">{{ progressLabel(row.progress) }}</el-tag>
            </div>
            <h2 class="mt-3 font-semibold text-lg">{{ row.title }}</h2>
            <p class="mt-2 line-clamp-2 text-sm text-slate-600">{{ row.goal }}</p>
            <div class="flex items-center justify-between text-sm mt-5">
              <span class="text-slate-500">{{ row.published_revision ? '已发布第 ' + row.published_revision + ' 版' : row.progress === 'restricted' ? '仅显示可见版本' : '尚未发布' }}</span>
              <span class="text-blue-700">{{ row.progress === 'submitted' ? '核对报告' : '查看调查' }} →</span>
            </div>
          </router-link>
        </div>
        <div v-else class="card py-10 text-center text-slate-500">当前范围内没有正式调查，历史问答可在分析会话中查看。</div>
        <el-pagination v-if="total > pageSize" class="justify-center mt-6" :current-page="page" :page-size="pageSize"
          :total="total" :pager-count="5" layout="prev, pager, next" @current-change="changePage" />
      </template>
      <template v-else-if="task">
        <section class="card brief">
          <div class="flex items-center flex-wrap gap-2 text-sm">
            <el-tag :type="progressType(task.progress)">{{ progressLabel(task.progress) }}</el-tag>
            <span>{{ sources[task.source.kind] }}</span>
            <router-link v-if="investigationSourceLink(task.source)" class="text-blue-700" :to="investigationSourceLink(task.source)">返回来源 ↗</router-link>
            <span v-if="task.published_revision" class="text-emerald-700">已发布第 {{ task.published_revision }} 版</span>
            <router-link v-if="runs.length" :to="sessionLink(runs[0])" class="text-blue-700 ml-auto">
              {{ runs[0].status === 'awaiting_approval' ? '处理审批' : '查看最近会话' }} →
            </router-link>
          </div>
          <p class="leading-7 mt-3 whitespace-pre-wrap">{{ task.goal }}</p>
          <details :open="!isMobile" class="text-sm mt-2 text-slate-600">
            <summary class="cursor-pointer">范围与预期成果</summary>
            <div class="grid sm:grid-cols-2 gap-4 mt-2">
              <p class="whitespace-pre-wrap"><b>范围</b>　{{ task.scope }}</p>
              <p class="whitespace-pre-wrap"><b>交付</b>　{{ task.expected }}</p>
            </div>
            <p class="mt-2 text-xs">工作区 {{ task.workspace_id }} · 创建者 {{ task.owner_user_id }}</p>
            <router-link v-if="task.context_session_id" class="text-blue-700" :to="{ name: 'agent-analysis-detail', params: {sessionId: task.context_session_id} }">查看原会话</router-link>
          </details>
        </section>
        <div class="task-layout">
          <div class="space-y-4 min-w-0">
            <section v-if="versions.length" class="card">
              <div class="flex items-center justify-between gap-2 mb-2">
                <b>成果版本</b>
                <button v-if="isMobile" type="button" class="text-blue-700 text-sm py-2" @click="historyOpen = true">运行历史 →</button>
              </div>
              <div class="versions">
                <router-link v-for="row in versions" :key="row._id" class="version"
                  :class="{ chosen: row._id === report?._id }" :to="taskLink(taskId, row._id)">
                  第 {{ row.revision }} 版 · {{ reportStates[row.status] }}
                  <span v-if="row.checks?.length" class="text-amber-700">需复核</span>
                </router-link>
                <el-button v-if="detail.more_reports" text type="primary" :loading="loadingOlder" @click="loadOlder('reports')">更早版本</el-button>
              </div>
            </section>
            <div v-if="!isMobile || !versions.length" class="card">
              <AnalysisRunList :runs="runs" :more="detail.more_runs" :loading="loadingOlder" @more="loadOlder('runs')" />
            </div>
          </div>
          <section class="min-w-0">
            <ReportReview v-if="report" :key="report._id" :report="report" v-model:note="notes[report._id]" @refresh="load">
              <template #comparison>
                <details v-if="versions.length > 1" class="text-sm mt-4">
                  <summary class="cursor-pointer text-blue-700 py-2">比较其他版本</summary>
                  <el-select v-model="compareId" clearable placeholder="选择对照版本" @change="compare">
                    <el-option v-for="row in versions.filter(v => v._id !== report._id)" :key="row._id" :value="row._id" :label="'对照第 ' + row.revision + ' 版'" />
                  </el-select>
                  <p v-if="compareError" class="mt-2 text-amber-800">{{ compareError }}</p>
                  <div v-if="other" class="space-y-3 mt-3">
                    <p class="text-slate-600">对照版 → 当前版 · {{ differences.length }} 条结论变化</p>
                    <p v-if="other.payload.summary !== report.payload.summary">原摘要 · {{ other.payload.summary }}</p>
                    <div v-for="item in differences" :key="item.id" class="rounded-lg p-3 bg-slate-50">
                      <b>{{ item.change }} · {{ item.id }}</b>
                      <p v-if="item.before" class="text-rose-800 mt-1">原 · {{ item.before.text }}</p>
                      <p v-if="item.current" class="text-emerald-800 mt-1">现 · {{ item.current.text }}</p>
                      <details v-if="item.before" class="mt-2">
                        <summary class="cursor-pointer">原判断及引用</summary>
                        <ReportEvidence :item="item.before" :checks="other.checks.filter(row => row.conclusion_id === item.id)" />
                      </details>
                    </div>
                  </div>
                </details>
              </template>
              <template #continue>
                <el-button v-if="canRerun" @click="rerunOpen = true">重新调查</el-button>
                <el-button v-else-if="runs.length" @click="router.push(sessionLink(runs[0]))">前往会话</el-button>
              </template>
            </ReportReview>
            <div v-else class="card">
              <h2 class="text-lg font-semibold">{{ task.progress === 'restricted' ? '当前可见范围内没有报告' : '暂无报告版本' }}</h2>
              <p class="text-slate-500 my-3 text-sm">阶段发现和未完成的分析保留在对应会话。完成调查并提交结构化成果后，可在这里审核。</p>
              <router-link v-if="runs.length" class="text-blue-700" :to="sessionLink(runs[0])">查看本轮进度与阶段发现 →</router-link>
            </div>
          </section>
        </div>
        <MobileSheet v-if="isMobile" v-model="historyOpen" title="调查进度">
          <AnalysisRunList :runs="runs" :more="detail.more_runs" :loading="loadingOlder" @more="loadOlder('runs')" />
        </MobileSheet>
        <MobileActionBar v-if="isMobile && (!report || report.restricted)">
          <el-button v-if="runs.length" @click="router.push(sessionLink(runs[0]))">前往会话</el-button>
          <el-button v-if="canRerun" type="primary" @click="rerunOpen = true">重新调查</el-button>
        </MobileActionBar>
        <el-dialog v-model="rerunOpen" title="重新调查" width="min(540px, 94vw)" append-to-body :close-on-click-modal="false">
          <p class="text-sm text-slate-600 mb-4">沿用任务目标和范围，使用当前引擎配置与来源创建独立会话。将重新计算模型和工具用量，已有版本保持不变。</p>
          <el-input v-model="followup" type="textarea" :rows="4" placeholder="本轮需要核实的变化或退回意见，留空沿用原调查目标" />
          <AnalysisBudgetFields v-model="limits" class="mt-4" />
          <template #footer>
            <el-button @click="rerunOpen = false">取消</el-button>
            <el-button type="primary" :loading="submitting" @click="rerun">创建新一轮</el-button>
          </template>
        </el-dialog>
      </template>
    </main>
  </div>
</template>

<script setup>
import { computed, ref, onBeforeUnmount, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Refresh } from '@element-plus/icons-vue'
import Header from '@/components/Header.vue'
import FunctionalPageHeader from '@/components/page-header/FunctionalPageHeader.vue'
import MobileSheet from '@/components/mobile/MobileSheet.vue'
import MobileActionBar from '@/components/mobile/MobileActionBar.vue'
import AgentStartButton from '@/components/agent/AgentStartButton.vue'
import AnalysisRunList from '@/components/agent/AnalysisRunList.vue'
import AnalysisBudgetFields from '@/components/agent/AnalysisBudgetFields.vue'
import ReportReview from '@/components/agent/ReportReview.vue'
import ReportEvidence from '@/components/agent/ReportEvidence.vue'
import { useMobileViewport } from '@/composables/useMobileViewport'
import { agentApi } from '@/api/agent'
import { getAuthState } from '@/stores/auth'
import { safeMode } from '@/stores/safeMode'
import { hasPerm } from '@/utils/permissionKit'
import { PERM } from '@/utils/permissions'
import { formatDateTime } from '@/utils/action'
import { getAgentSessionStatusLabel } from '@/utils/agent/sessionStatus'
import { taskOutcomes, reportStates, analysisRequest, budgetValues, taskLink, sessionLink,
  investigationSourceLink, compareConclusions } from '@/utils/agent/investigation'

const route = useRoute()
const router = useRouter()
const { isMobile } = useMobileViewport()
const sources = { manual: '手动调查', entity: '实体', target: '情报目标', action: '行动', alert: '告警' }
const taskId = computed(() => String(route.params.taskId || ''))
const reportId = computed(() => String(route.query.report || ''))
const auth = getAuthState()
const perm = PERM.operations.agent
const canRead = computed(() => hasPerm(perm.report.read) && hasPerm(perm.session.read))
const canStart = computed(() => canRead.value && hasPerm(perm.report.create) && hasPerm(perm.agent.execute) && hasPerm(perm.agent.read))
const pageSize = 18
const tasks = ref([])
const page = ref(1)
const total = ref(0)
const source = ref(String(route.query.source_kind || ''))
const agents = ref([])
const loading = ref(false)
const error = ref('')
const detail = ref(null)
const task = computed(() => detail.value?.task)
const runs = computed(() => detail.value?.runs || [])
const versions = computed(() => detail.value?.reports || [])
const report = ref(null)
const notes = ref({})
const historyOpen = ref(false)
const loadingOlder = ref(false)
const other = ref(null)
const compareId = ref('')
const compareError = ref('')
const differences = computed(() => compareConclusions(report.value.payload.conclusions, other.value.payload.conclusions))
const rerunOpen = ref(false)
const limits = ref({})
const followup = ref('')
const submitting = ref(false)
const canRerun = computed(() => canStart.value && task.value && runs.value.length > 0
  && ['completed', 'failed', 'cancelled', 'interrupted'].includes(runs.value[0].status))
let submission
let generation = 0
let progressTimer

function progressLabel(value) {
  if (value === 'restricted') return '本轮访问受限'
  return reportStates[value] || taskOutcomes[value] || (value === 'created' ? '已创建' : getAgentSessionStatusLabel(value))
}

function progressType(value) {
  if (['published', 'completed', 'succeeded'].includes(value)) return 'success'
  if (['returned', 'failed'].includes(value)) return 'danger'
  return ['needs_review', 'awaiting_approval', 'submitted', 'partial'].includes(value) ? 'warning' : 'info'
}

function changePage(value) {
  page.value = value
  load()
}

function openNewTask({ taskId }) {
  if (taskId) router.push(taskLink(taskId))
}

function scheduleProgress(token) {
  clearTimeout(progressTimer)
  if (token !== generation || !detail.value || !taskId.value || !canRead.value) return
  const current = runs.value[0]
  if (!current || !['queued', 'running', 'awaiting_approval', 'paused'].includes(current.status)) return
  progressTimer = setTimeout(async () => {
    if (token !== generation) return
    if (document.hidden || loadingOlder.value) return scheduleProgress(token)
    try {
      const { data } = await agentApi.getTask(taskId.value)
      if (token !== generation) return
      const latest = data.runs[0]
      if (!latest || latest._id !== current._id || !['queued', 'running', 'awaiting_approval', 'paused'].includes(latest.status)) {
        return load()
      }
      detail.value.task = data.task
      detail.value.runs[0] = latest
    } catch (e) {
      if (token !== generation) return
      if (e.response) return load()
    }
    scheduleProgress(token)
  }, ['paused', 'awaiting_approval'].includes(current.status) ? 8000 : 3000)
}

async function load() {
  clearTimeout(progressTimer)
  const token = ++generation
  error.value = ''
  loadingOlder.value = false
  compareId.value = ''
  compareError.value = ''
  other.value = null
  detail.value = null
  report.value = null
  tasks.value = []
  agents.value = []
  historyOpen.value = false
  if (!canRead.value) return
  loading.value = true
  try {
    if (!taskId.value && reportId.value) {
      const { data } = await agentApi.getReport(reportId.value)
      if (token !== generation) return
      if (!data.task_id) throw new Error('报告访问受限')
      return router.replace(taskLink(data.task_id, data._id))
    }
    if (!taskId.value) {
      const { data } = await agentApi.getTasks({ page: page.value, page_size: pageSize, source_kind: source.value || undefined, source_id: route.query.source_kind === source.value ? route.query.source_id : undefined })
      if (token !== generation) return
      tasks.value = data.items
      total.value = data.total
      if (canStart.value) {
        const options = await agentApi.getAgentsConfigList().catch(() => null)
        if (token === generation) agents.value = (options?.data || []).map(item => ({ label: item.name, value: item.id }))
      }
      return
    }
    const { data } = await agentApi.getTask(taskId.value)
    if (token !== generation) return
    const selected = reportId.value || data.reports[0]?._id
    data.next_revision_cursor = data.reports.at(-1)?.revision
    if (selected) {
      const result = await agentApi.getReport(selected)
      if (token !== generation) return
      const row = result.data
      if (row.task_id !== taskId.value && !(row.restricted && data.reports.some(item => item._id === selected))) {
        throw new Error('所选报告与任务不匹配')
      }
      if (!data.reports.some(item => item._id === selected)) data.reports.push({ _id: row._id, revision: row.revision, status: row.status })
      report.value = row
    }
    detail.value = data
    scheduleProgress(token)
  } catch (e) {
    if (token === generation) error.value = e.message || '调查不存在或当前无权查看'
  } finally {
    if (token === generation) loading.value = false
  }
}

async function loadOlder(kind) {
  if (loadingOlder.value) return
  const token = generation
  loadingOlder.value = true
  try {
    const params = kind === 'runs' ? { run_offset: runs.value.length } : { before_revision: detail.value.next_revision_cursor || versions.value.at(-1).revision }
    const { data } = await agentApi.getTask(taskId.value, params)
    if (generation !== token) return
    const known = new Set(detail.value[kind].map(row => row._id))
    detail.value[kind].push(...data[kind].filter(row => !known.has(row._id)))
    detail.value['more_' + kind] = data['more_' + kind]
    if (kind === 'reports') detail.value.next_revision_cursor = data.reports.at(-1)?.revision
  } catch (e) {
    if (generation === token) error.value = e.message || '无法加载历史记录'
  } finally {
    if (generation === token) loadingOlder.value = false
  }
}

async function compare(id) {
  const token = generation
  other.value = null
  compareError.value = ''
  if (!id) return
  try {
    const { data } = await agentApi.getReport(id)
    if (generation !== token || compareId.value !== id) return
    if (data.restricted || data.task_id !== taskId.value) throw new Error('对照版本受限')
    other.value = data
  } catch (e) {
    if (generation === token && compareId.value === id) compareError.value = e.message || '无法比较版本'
  }
}

async function rerun() {
  if (submitting.value || !canRerun.value) return
  const token = generation
  submission = analysisRequest({
    agent_id: task.value.agent_id, mode: 'formal', task_id: taskId.value,
    previous_run_id: runs.value[0]._id, user_prompt: followup.value.trim() || task.value.goal,
    budget_limits: budgetValues(limits.value),
  }, submission)
  submitting.value = true
  try {
    const { data } = await agentApi.startAgent(submission.data)
    if (generation !== token) return
    submission = null
    rerunOpen.value = false
    router.push(sessionLink(data))
  } catch (e) {
    if (generation === token) error.value = e.message || '创建新一轮失败'
  } finally {
    if (generation === token) submitting.value = false
  }
}

watch([taskId, () => auth.sessionId, () => auth.authorizationVersion, safeMode], () => {
  notes.value = {}
  followup.value = ''
  limits.value = {}
  submission = null
  submitting.value = false
  rerunOpen.value = false
}, { flush: 'sync' })
watch(() => route.query.source_id, () => {
  source.value = String(route.query.source_kind || '')
  page.value = 1
})
watch([taskId, reportId, () => route.query.source_id, () => auth.sessionId, () => auth.authorizationVersion, canRead, safeMode], load, { immediate: true })
onBeforeUnmount(() => {
  generation++
  clearTimeout(progressTimer)
})
</script>

<style scoped>
.investigation { min-height: 100vh; background: #f6f8fc; color: #182437; }
main { max-width: 1480px; margin: auto; padding: 28px clamp(20px, 4vw, 60px) 72px; overflow-wrap: anywhere; }
.heading { display: flex; justify-content: space-between; align-items: center; flex-shrink: 0; }
.heading h1 { overflow-wrap: anywhere; font-weight: 700; line-height: 1.4; margin-top: 6px; }
.refresh { display: grid; place-items: center; color: #335997; background: white; border: 1px solid #dde4ee; border-radius: 10px; width: 40px; height: 40px; font-size: 20px; }
.card { background: white; padding: 20px; border: 1px solid #e2e8f0; border-radius: 16px; }
.task-list { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 345px), 1fr)); gap: 16px; }
.entry:hover { border-color: #93b4f4; box-shadow: 0 4px 12px #1b457709; }
.brief { margin-bottom: 16px; }
.task-layout { display: grid; grid-template-columns: 265px minmax(0, 1fr); align-items: start; gap: 16px; }
.versions { display: flex; flex-direction: column; gap: 6px; }
.version { border-radius: 8px; padding: 10px; font-size: 14px; line-height: 22px; color: #52637a; }
.version.chosen { background: #edf4ff; color: #1d4ed8; font-weight: 600; }
@media (max-width: 767px) {
  main { padding: 16px 12px calc(var(--mobile-nav-height) + 24px); }
  .heading h1 { font-size: 21px; }
  .heading { gap: 6px; padding: 16px 12px 0; }
  .refresh { width: 44px; height: 44px; }
  .card { padding: 14px; }
  .task-layout { display: block; }
  .task-layout > section { margin-top: 12px; }
  .versions { flex-direction: row; overflow-x: auto; }
  .version { white-space: nowrap; min-height: 44px; }
  .heading :deep(button) { min-height: 44px; }
  .brief summary { line-height: 44px; }
}
</style>
