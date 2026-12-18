<template>
  <div v-if="report.restricted" role="alert" class="card text-amber-800">
    <b>部分来源已受限或暂时无法核验。</b> 为保护来源内容，已隐藏报告正文、摘要和附件。
    <ul v-if="report.checks?.length" class="mt-3 space-y-1 text-sm">
      <li v-for="(issue, index) in report.checks" :key="index">
        <span v-if="issue.conclusion_id">结论 {{ issue.conclusion_id }} · </span>{{ issue.message }}
      </li>
    </ul>
  </div>
  <div v-else class="report-layout">
    <article class="card min-w-0">
      <header class="flex items-center gap-2 flex-wrap">
        <h2 class="text-lg font-semibold">调查报告 · 第 {{ report.revision }} 版</h2>
        <el-tag :type="report.status === 'published' ? 'success' : 'info'">{{ reportStates[report.status] }}</el-tag>
        <span class="text-xs text-slate-500">{{ formatDateTime(report.created_at) }}</span>
      </header>
      <p v-if="report.run_eligible === false" class="mt-3 rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
        本版尚未满足送审条件。只有成功结束的运行所提交的最终版本可送审。
      </p>
      <p v-if="report.checks.length" class="mt-3 bg-amber-50 p-3 rounded-lg text-amber-900" role="alert">
        {{ report.checks.length }} 处引用需要复核。保留本版原文，暂停送审、发布和知识写入。
      </p>
      <p class="my-4 leading-7 whitespace-pre-wrap">{{ report.payload.summary }}</p>
      <slot name="comparison" />
      <h3 class="font-semibold my-3">结论与依据 · {{ report.payload.conclusions.length }}</h3>
      <section v-for="item in report.payload.conclusions" :key="item.id" class="conclusion"
        :class="{ current: !isMobile && selected.id === item.id }">
        <button type="button" class="block w-full text-left p-3" @click="focusEvidence(item)">
          <span class="flex items-center gap-2 flex-wrap text-xs">
            <b class="badge" :class="item.kind">{{ labels[item.kind] }}</b>
            <span class="text-slate-500">{{ item.id }}</span>
            <span v-if="item.confidence">可信度 {{ confidence[item.confidence] }}</span>
            <b v-if="issues(item).length" class="text-red-700">引用失效</b>
          </span>
          <span class="block my-2 leading-6">{{ item.text }}</span>
          <span class="text-blue-700 text-xs">核对 {{ item.evidence.length }} 条依据
            <span v-if="item.counterevidence.length" class="text-amber-700"> · {{ item.counterevidence.length }} 条反证</span> →
          </span>
        </button>
        <el-checkbox v-if="item.kind === 'fact' && (mayPublish || mayTransfer)" class="ml-3 mb-1"
          :model-value="checked.includes(item.id)" :disabled="Boolean(report.checks.length) || busy"
          @change="toggleFact(item.id, $event)">
          {{ mayPublish ? '已核对原文及反证，确认此事实' : '选入知识变更' }}
        </el-checkbox>
      </section>
      <template v-for="[field, title] in sections" :key="field">
        <h3 v-if="report.payload[field].length" class="font-semibold mt-5 mb-2">{{ title }}</h3>
        <ul class="list-disc pl-5 leading-6 text-sm">
          <li v-for="(text, index) in report.payload[field]" :key="index">{{ text }}</li>
        </ul>
      </template>
      <AnalysisArtifact v-for="id in report.payload.artifact_ids" :key="id" :artifact-id="id" :run-id="report.run_id" />
      <div v-if="report.reviews.length" class="mt-5 space-y-2">
        <h3 class="font-semibold">审核记录</h3>
        <p v-for="entry in report.reviews" :key="entry.id" class="text-sm">
          <span class="text-slate-500">{{ formatDateTime(entry.at) }} · {{ entry.actor }}</span>
          {{ actions[entry.action] }} {{ entry.note }}
        </p>
      </div>
      <div v-if="report.transfers?.length" class="mt-5 space-y-2">
        <h3 class="font-semibold">知识变更记录</h3>
        <router-link v-for="run in report.transfers" :key="run._id" :to="sessionLink(run)" class="block text-sm text-blue-700">
          {{ run.transfer.kind === 'wiki' ? 'Wiki' : '证据链' }} · {{ run.transfer.target_id }}
          · {{ getAgentSessionStatusLabel(run.status) }} →
          <span class="block text-xs text-slate-600">{{ run.error_message || run.result?.payload?.message }}</span>
          <span v-if="run.result?.payload?.operation_id" class="block text-xs text-slate-500">回执 {{ run.result.payload.operation_id }} · 版本 {{ run.result.payload.revision ?? '待核对' }}</span>
        </router-link>
      </div>
      <div v-if="canReview || mayTransfer" ref="actionPanel" class="mt-5 border-t border-slate-100 pt-4">
        <p v-if="mayPublish" class="mb-2 text-sm">已核实 {{ checked.length }} / {{ facts.length }} 条事实。发布前请检查摘要是否清楚区分推断和假设。</p>
        <el-input v-if="canReview" v-model="note" type="textarea" :rows="3" maxlength="4000"
          aria-label="审核意见" placeholder="填写审核意见，退回时必填" />
        <div class="flex flex-wrap mt-3 gap-y-2">
          <el-button v-if="maySubmit" type="primary" :disabled="blocked" :loading="busy" @click="review('submit')">提交审核</el-button>
          <el-button v-if="mayReturn" :disabled="busy || !note.trim()" @click="review('return')">退回修订</el-button>
          <el-button v-if="mayPublish" type="primary" :disabled="blocked || checked.length !== facts.length" :loading="busy" @click="review('publish')">确认发布</el-button>
          <el-button v-if="mayTransfer" :disabled="blocked || !checked.length || checked.length > 30" type="primary" @click="transferOpen = true">
            发起知识变更（{{ checked.length }}/30）
          </el-button>
        </div>
      </div>
      <p v-else-if="report.status === 'returned'" class="mt-4 text-amber-700">此版本已退回。继续调查可生成新版本。</p>
    </article>
    <aside v-if="!isMobile" class="card evidence-pane">
      <ReportEvidence :item="selected" :checks="issues(selected)" />
    </aside>
    <MobileSheet v-else v-model="showEvidence" title="结论与来源" destroy-on-close>
      <ReportEvidence :item="selected" :checks="issues(selected)" />
      <template #footer>
        <el-button class="w-full" @click="showEvidence = false">返回报告</el-button>
      </template>
    </MobileSheet>
    <el-dialog v-model="transferOpen" append-to-body title="创建独立审批" width="min(480px, 94vw)">
      <p class="text-sm mb-4">将 {{ checked.length }} 条已发布事实追加到现有目标。请在审批会话中核对变更预览，批准后才会写入。</p>
      <el-form label-position="top">
        <el-form-item label="目标类型">
          <el-radio-group v-model="destination.kind" @change="destination.target_id = ''; destination.expected_revision = undefined">
            <el-radio-button v-if="canWiki" value="wiki">Wiki 章节</el-radio-button>
            <el-radio-button v-if="canEvidence" value="evidence">证据链节点</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="目标编号"><el-input v-model.trim="destination.target_id" maxlength="200" /></el-form-item>
        <el-form-item label="已核对的目标修订号"><el-input-number v-model="destination.expected_revision" :min="1" :precision="0" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="transferOpen = false">取消</el-button>
        <el-button type="primary" :disabled="blocked || !destination.target_id || !destination.expected_revision" :loading="busy" @click="transfer">查看变更预览</el-button>
      </template>
    </el-dialog>
    <MobileActionBar v-if="isMobile" aria-label="报告操作">
      <slot name="continue" />
      <el-button v-if="canReview || mayTransfer" type="primary" @click="actionPanel?.scrollIntoView({ block: 'center' })">{{ canReview ? '审核操作' : '知识变更' }}</el-button>
    </MobileActionBar>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { agentApi } from '@/api/agent'
import { PERM } from '@/utils/permissions'
import { hasPerm } from '@/utils/permissionKit'
import { formatDateTime } from '@/utils/action'
import { useMobileViewport } from '@/composables/useMobileViewport'
import { reportStates, sessionLink } from '@/utils/agent/investigation'
import { getAgentSessionStatusLabel } from '@/utils/agent/sessionStatus'
import MobileSheet from '@/components/mobile/MobileSheet.vue'
import MobileActionBar from '@/components/mobile/MobileActionBar.vue'
import ReportEvidence from './ReportEvidence.vue'
import AnalysisArtifact from './AnalysisArtifact.vue'

const props = defineProps({ report: { type: Object, required: true } })
const note = defineModel('note', { type: String, default: '' })
const emit = defineEmits(['refresh'])
const router = useRouter()
const { isMobile } = useMobileViewport()
const labels = { fact: '事实', inference: '分析推断', hypothesis: '未证实假设' }
const confidence = { high: '高', medium: '中', low: '低' }
const actions = { submit: '送审', publish: '发布', return: '退回' }
const sections = [['uncertainties', '仍待核实'], ['recommendations', '建议'], ['operation_ids', '业务操作编号']]
const selected = ref(props.report.payload?.conclusions[0])
const facts = computed(() => props.report.payload?.conclusions.filter(item => item.kind === 'fact') || [])
const checked = ref([])
const busy = ref(false)
const actionPanel = ref(null)
const blocked = computed(() => busy.value || props.report.run_eligible === false || Boolean(props.report.checks.length))
const showEvidence = ref(false)
const transferOpen = ref(false)
const reportPerm = PERM.operations.agent.report
const maySubmit = computed(() => props.report.status === 'draft' && hasPerm(reportPerm.create))
const mayReturn = computed(() => props.report.status === 'submitted' && hasPerm(reportPerm.update))
const mayPublish = computed(() => props.report.status === 'submitted' && hasPerm(reportPerm.execute))
const canReview = computed(() => maySubmit.value || mayReturn.value || mayPublish.value)
const canWiki = computed(() => hasPerm(PERM.operations.target.wiki.read) && hasPerm(PERM.operations.target.wiki.create))
const canEvidence = computed(() => hasPerm(PERM.operations.evidence.chain.read) && hasPerm(PERM.operations.evidence.chain.update))
const mayTransfer = computed(() => props.report.status === 'published' && facts.value.length > 0 && hasPerm(reportPerm.update)
  && hasPerm(PERM.operations.agent.agent.execute) && (canWiki.value || canEvidence.value))
const destination = reactive({ kind: canWiki.value ? 'wiki' : 'evidence', target_id: '', expected_revision: undefined })
let active = true

function issues(item) {
  return props.report.checks.filter(row => row.conclusion_id === item.id)
}

function focusEvidence(item) {
  selected.value = item
  if (isMobile.value) showEvidence.value = true
}

function toggleFact(id, value) {
  checked.value = value ? [...new Set([...checked.value, id])] : checked.value.filter(key => key !== id)
}

async function review(action) {
  if (busy.value) return
  busy.value = true
  try {
    const result = await agentApi.reviewReport(props.report._id, {
      action, expected_revision: props.report.revision, note: note.value.trim(),
      confirmed_facts: action === 'publish' ? checked.value : [],
    })
    if (!active) return
    if (result.code === 0) {
      note.value = ''
      ElMessage.success('已' + actions[action])
    }
  } catch {
    // 并发审核或来源变化时用服务端最新状态重建页面，保留未提交意见。
  } finally {
    busy.value = false
    if (active) emit('refresh')
  }
}

async function transfer() {
  if (blocked.value || !mayTransfer.value) return
  busy.value = true
  try {
    const { data } = await agentApi.transferReport(props.report._id, { ...destination, conclusion_ids: checked.value })
    if (active && data?.session_id) router.push(sessionLink(data))
  } catch {
    if (active) emit('refresh')
  } finally {
    busy.value = false
  }
}

onBeforeUnmount(() => { active = false })
</script>

<style scoped>
.card { background: white; padding: 22px; border: 1px solid #e2e8f0; border-radius: 16px; overflow-wrap: anywhere; }
.report-layout { display: grid; gap: 16px; grid-template-columns: minmax(0, 1.4fr) minmax(260px, 1fr); align-items: start; }
.conclusion { border: 1px solid #e2e8f0; border-radius: 12px; margin: 10px 0; font-size: 14px; }
.conclusion.current { border-color: #93b4f4; background: #f6f9ff; }
.badge { border-radius: 6px; padding: 3px 8px; background: #e7f7ee; color: #166534; }
.badge.inference { background: #edf2ff; color: #3730a3; }
.badge.hypothesis { background: #fff4df; color: #92400e; }
.evidence-pane { position: sticky; top: 86px; max-height: calc(100vh - 116px); overflow-y: auto; }
@media (max-width: 1040px) { .report-layout { grid-template-columns: minmax(0, 1fr); } .evidence-pane { position: static; } }
@media (max-width: 767px) {
  .card { padding: 16px; }
  .card :deep(.el-checkbox) { min-height: 44px; white-space: normal; }
  .card :deep(.el-button) { min-height: 44px; }
  .card :deep(textarea) { font-size: 16px; }
}
</style>
