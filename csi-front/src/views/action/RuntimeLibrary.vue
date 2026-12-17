<template>
  <section class="library">
    <el-alert v-if="enabled === false" title="本机执行尚未启用，请检查组件目录和执行服务配置。" type="info" :closable="false"/>
    <template v-else>
      <Teleport defer to="#runtime-library-tools">
        <div class="bar" :class="{ 'mobile-bar': mobile }">
          <el-input v-model="keyword" clearable placeholder="搜索名称、组件 ID 或版本" aria-label="筛选制品">
            <template #prefix><Icon icon="mdi:magnify" class="text-gray-400" /></template>
          </el-input>
          <el-button :loading="loading" aria-label="更新列表" title="更新列表" @click="load">
            <Icon v-if="!loading" icon="mdi:refresh" class="text-lg" />
          </el-button>
          <el-button v-if="review && uploads.enabled" type="primary" :loading="busy" @click="packageFile.click()">
            <template #icon><Icon icon="mdi:upload-outline" /></template>上传 ZIP
          </el-button>
          <el-button v-if="review && uploads.ai_enabled" :disabled="busy" @click="draftOpen = true">
            <template #icon><Icon icon="mdi:creation-outline" /></template>AI 生成采集器
          </el-button>
          <input ref="packageFile" type="file" accept=".zip" hidden @change="upload" />
        </div>
      </Teleport>
      <CollectorDraft v-if="review && uploads.ai_enabled" v-model="draftOpen" :mobile="mobile" @created="created"/>
      <p v-if="review" class="review-hint"><Icon icon="mdi:information-outline" class="shrink-0 text-lg" />{{ uploads.enabled ? '上传后只进行静态校验。请先审查全部源码，再使用脱敏样本试跑。' : '未连接审核目录，可使用离线导入工具。' }}</p>
      <el-alert v-if="message" :title="message" type="error" :closable="false"/>
      <el-alert v-if="review && uploads.enabled && uploads.online === false" type="warning" :closable="false"
        title="审核服务暂未上报心跳，上传内容会保留并等待处理。"/>
      <div v-if="mobile" class="deck mobile-action-list" v-loading="loading && !visible.length">
        <button v-for="row in visible" :key="row.key" @click="show(row)">
          <div class="row"><b>{{ row.name }}</b><el-tag :type="row.tone">{{ row.label }}</el-tag></div>
          <span>版本 {{ row.version }} · {{ row.sha.slice(0,12) }}</span>
          <small>{{ row.subtitle }}</small><span>{{ row.hint }}</span>
        </button>
        <el-empty v-if="!loading && !visible.length" description="暂无匹配的记录"/>
      </div>
      <div v-else v-loading="loading" element-loading-text="加载中..." class="space-y-4 min-h-50">
        <RuntimeRecordCard
          v-for="row in visible" :key="row.key"
          :icon="review ? 'mdi:file-check-outline' : tab === 'collectors' ? 'mdi:web' : 'mdi:cube-outline'"
          :title="row.name" :status="row.label" :tone="row.tone"
          :action="review ? '审核详情' : '版本管理'"
          :action-icon="review ? 'mdi:eye' : 'mdi:source-branch'"
          @open="show(row)"
        >
          <div class="flex items-center gap-2 min-w-0">
            <Icon icon="mdi:identifier" class="text-cyan-500 shrink-0" />
            <span class="text-gray-600 shrink-0">标识</span>
            <span class="font-mono">{{ row.subtitle }}</span>
          </div>
          <div class="flex items-center gap-2">
            <Icon icon="mdi:tag-outline" class="text-orange-500" />
            <span class="text-gray-600">版本</span>{{ row.version }}
          </div>
          <div class="flex items-center gap-2 min-w-0">
            <Icon :icon="review ? 'mdi:clock-outline' : 'mdi:code-tags'" class="text-purple-500 shrink-0" />
            <span class="text-gray-600 shrink-0">{{ review ? '上传时间' : '执行协议' }}</span>
            <span>{{ row.hint }}</span>
          </div>
          <div class="flex items-center gap-2">
            <Icon icon="mdi:fingerprint" class="text-gray-500" />
            <span class="text-gray-600">SHA-256</span>
            <code :title="row.sha">{{ row.sha.slice(0, 12) }}</code>
          </div>
        </RuntimeRecordCard>
        <el-empty v-if="!loading && !message && !visible.length" description="暂无匹配的记录" />
      </div>
    </template>
    <el-drawer v-model="open" :title="review ? '审核制品' : '版本管理'" :direction="mobile ? 'btt' : 'rtl'" :size="mobile ? '90%' : '620px'" append-to-body>
      <section v-if="selected" class="sheet">
        <div class="row"><h2>{{ selected.name }} {{ selected.version }}</h2><el-tag :type="selected.tone">{{ selected.label }}</el-tag></div>
        <p>{{ selected.subtitle }}</p><small>SHA-256 · {{ selected.sha }}</small>
        <p v-if="selected.result?.message" class="warn">{{ selected.result.message }}</p>
        <template v-if="review">
          <div v-if="selected.retry_of || selected.retry_id" class="attempts">
            <b>第 {{ selected.attempt || 1 }} 次试跑</b>
            <el-button v-if="selected.retry_of" link type="primary" @click="openAttempt(selected.retry_of)">查看上次失败</el-button>
            <el-button v-if="selected.retry_id" link type="primary" @click="openAttempt(selected.retry_id)">查看后续复测</el-button>
          </div>
          <p>提交人 {{ selected.operator }} · {{ selected.hint }}</p>
          <p v-if="selected.review">审核人 {{ selected.review.operator }} · {{ formatDateTime(selected.review.at) }}</p>
          <el-alert v-if="['checking','testing'].includes(selected.state)" title="等待审核服务处理，列表将自动更新。" type="info" :closable="false"/>
          <p v-if="selected.sample_error" class="warn">{{ selected.sample_error }}</p>
          <p v-if="selected.comparison_error" class="warn">{{ selected.comparison_error }}</p>
          <TrialComparison v-if="selected.previous_trial" :key="selected.id" :row="selected" :mobile="mobile"/>
          <RequestUsage :stats="selected.result?.request_stats" :mobile="mobile" :budget="selected.policy?.request_budget"/>
          <section v-if="selected.result?.check" class="comparison" :class="{ mobile }">
            <h3>全量样本对照</h3>
            <p>列表页 {{ selected.result.check.pages }} / {{ selected.result.check.expected_pages }} · 文章 {{ selected.result.check.articles }} / {{ selected.result.check.expected_articles }} · 已去重 {{ selected.result.check.duplicate_count }} 次</p>
            <p v-if="selected.result.check.detail_requests != null">详情请求 {{ selected.result.check.detail_requests }} 次 · 独立详情 {{ selected.result.check.unique_details }} 页</p>
            <p v-if="selected.result.check.errors" class="warn">发现 {{ selected.result.check.errors }} 项问题，最多展示前 20 项</p>
            <p v-else>全部预期匹配</p>
            <div v-for="(issue,i) in selected.result.check.issues" :key="i"><b>{{ issue.reason }}</b><code>{{ issue.url }}</code></div>
            <details v-if="selected.result.check.duplicates.length"><summary>查看重复地址（最多 10 个）</summary>
              <div v-for="(item,i) in selected.result.check.duplicates" :key="i"><b>重复 {{ item.count }} 次</b><code>{{ item.url }}</code></div>
            </details>
          </section>
          <details v-for="(text,file) in selected.source" :key="file" :open="!selected.can_retry"><summary>{{ file }}</summary><pre>{{ text }}</pre></details>
          <template v-if="(selected.state === 'pending' || selected.can_retry) && selected.source">
            <h3>{{ selected.can_retry ? '修正样本并复测' : '脱敏样本' }}</h3>
            <p v-if="selected.can_retry">已载入上次试跑的样本。只能修改本次样本，代码和版本保持不变。若需修改代码或分页策略，请提交新版本。</p>
            <p v-if="selected.origin === 'ai_json_html'" class="warn">请检查 Python 源码中的列表路径、翻页地址和详情选择器。占位样本复用同一份 HTML，请按文章地址替换详情并同步修改预期。pages 只填写 JSON 接口地址。</p>
            <p v-else-if="selected.origin === 'ai_json_feed'" class="warn">JSON 接口生成的 Python 代码。请逐项检查 CONFIG 中的地址、数组路径、字段和翻页方式，确认源码可信后再试跑。预览最多显示三篇。</p>
            <p v-else-if="selected.requires_check" class="warn">分页占位样本复用同一份详情。请核对预期列表页与文章地址，保留 rule_expectations，可在每篇文章中填写 title 和 contains 核对标题和正文。</p>
            <p v-else-if="selected.origin === 'ai_rules'" class="warn">AI 规则仅覆盖栏目首屏。占位样本只验证结构，所有文章链接已合并。请核对选择器并用脱敏实页样本复测。</p>
            <p>仅可信代码可试跑。请确认样本没有真实凭据或生产队列。</p>
            <div v-if="selected.can_retry" class="attempts">
              <el-button plain :disabled="busy" @click="restoreSample">恢复上次样本</el-button>
              <small>修改只保存在当前页面</small>
            </div>
            <input type="file" accept=".json" @change="readSample"/>
            <div v-if="resources.length" class="debugger" :class="{ mobile }">
              <label>调试内容
                <select v-model="resourceUrl" aria-label="调试内容">
                  <option value="">完整 JSON 与预期</option>
                  <option v-for="(entry,i) in resources" :key="entry.url" :value="entry.url">
                    {{ entry.missing ? '缺失 · ' : entry.problem ? '需核对 · ' : '' }}{{ entry.label }} {{ i+1 }} · {{ entry.path }}
                  </option>
                </select>
              </label>
              <p v-if="resource">{{ resource.path }} · 直接编辑响应原文，自动写回 JSON。</p>
            </div>
            <el-input v-if="resource" v-model="responseText" type="textarea" :rows="mobile ? 12 : 9" aria-label="响应原文" placeholder="粘贴此地址的脱敏响应"/>
            <el-input v-else v-model="sample" type="textarea" :rows="6" aria-label="脱敏 JSON 样本" placeholder="粘贴 JSON 样本，或选择文件" />
            <section v-if="comparison" class="comparison" :class="{ mobile }" aria-live="polite">
              <h3>试跑前核对</h3>
              <p v-if="comparison.post">在完整 JSON 的请求数组中替换 response，保留 request 和 pages 中的请求体摘要。游标须与下页请求匹配，文章预期随内容更新。</p>
              <p v-else>替换响应时同步更新 article_expectations。pages 按采集顺序填写，articles 按完整地址填写标题 title 和正文片段 contains。</p>
              <p v-if="selected.policy">上限 {{ selected.policy.max_pages }} 页 · 请求预算 {{ selected.policy.request_budget }} 次<span v-if="comparison.requests"> · 样本需 {{ comparison.requests }} 次</span></p>
              <p v-if="comparison.error" class="warn">{{ comparison.error }}</p>
              <div v-else><b>{{ comparison.pages }} 页 · {{ comparison.articles }} 篇</b><span>核对标题 {{ comparison.titles }} 篇 · 核对正文 {{ comparison.bodies }} 篇</span></div>
            </section>
            <div class="actions"><el-button v-if="!selected.can_retry" :disabled="busy" @click="decide('reject')">拒绝</el-button>
              <el-button type="primary" :disabled="!sample.trim() || !!comparison?.error" :loading="busy" @click="decide(selected.can_retry ? 'retry' : 'approve')">{{ selected.can_retry ? '确认并复测' : '审核通过并试跑' }}</el-button></div>
          </template>
          <template v-if="selected.state === 'tested'">
            <h3>试跑通过</h3>
            <p>请在对应的组件或采集器列表核对版本后发布。</p>
            <p v-if="selected.inspection?.manifest.type === 'collector' && !selected.result.preview?.length" class="warn">本次样本未产出{{ selected.inspection.manifest.output?.type === 'post' ? '贴文' : selected.inspection.manifest.output?.type === 'forum' ? '帖子' : '文章' }}，请核对选择器与页面。</p>
            <pre v-for="(entry,idx) in selected.result.preview" :key="idx">{{ JSON.stringify(entry,null,2) }}</pre>
          </template>
        </template>
        <template v-else>
          <h3>当前路由</h3>
          <p>{{ routeLabel }} · 发布修订 {{ selected.current?.revision || 0 }}</p>
          <small>环境 · {{ selected.release.environment }}</small>
          <p>审核 {{ selected.approved?.operator || '—' }} · 试跑 {{ selected.tested ? formatDateTime(selected.tested.time) : '未完成' }}</p>
          <details open><summary>版本清单</summary><pre>{{ JSON.stringify(selected.manifest,null,2) }}</pre></details>
          <h3 v-if="selected.changes.length">与当前版本的差异</h3>
          <article v-for="diff in selected.changes" :key="diff.key">
            <b>{{ diff.key }}</b><pre>{{ JSON.stringify(diff.from) }} → {{ JSON.stringify(diff.to) }}</pre>
          </article>
          <h3>使用关系</h3>
          <p v-if="usageNote">{{ usageNote }}</p>
          <p v-if="usage?.potential">下列蓝图包含采集节点，实际影响取决于运行时选择的站点。</p>
          <ul><li v-for="blueprint in usage?.items" :key="blueprint._id">{{ blueprint.name }}</li></ul>
          <p v-if="usage?.more">仅展示前 100 个蓝图</p>
          <details v-if="selected.current?.history?.length"><summary>发布历史</summary>
            <p v-for="(entry,i) in selected.current.history.slice().reverse()" :key="i">{{ formatDateTime(entry.at) }} · {{ operations[entry.operation] }} {{ entry.release?.version }} · {{ entry.operator }}</p>
          </details>
          <div class="actions">
            <el-button v-if="!selected.active" type="primary" :disabled="!selected.tested || busy" @click="publish('activate')">{{ selected.rollback ? '回滚至此版本' : '发布此版本' }}</el-button>
            <el-button v-if="selected.active" type="danger" plain :disabled="busy" @click="publish('disable')">停用</el-button>
          </div>
          <p class="warn">如需撤回，可停用或回滚到已验证的本机版本。</p>
        </template>
      </section>
    </el-drawer>
  </section>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { Icon } from '@iconify/vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { formatDateTime } from '@/utils/action'
import { PERM } from '@/utils/permissions'
import { hasPerm } from '@/utils/permissionKit'
import { articleComparison, releases, sampleData, sampleResources } from '@/utils/runtimeCenter'
import TrialComparison from './TrialComparison.vue'
import RequestUsage from './RequestUsage.vue'
import RuntimeRecordCard from './RuntimeRecordCard.vue'
import CollectorDraft from './CollectorDraft.vue'
import { request } from '@/utils/request'

const props = defineProps({ tab:String, mobile:Boolean, enabled:{type:Boolean,default:undefined} })
const emit = defineEmits(['updated'])
const operations = { activate:'发布', disable:'停用' }
const labels = { checking:'校验中', pending:'待审核', rejected:'已拒绝', testing:'试跑中', tested:'试跑通过', failed:'未通过' }
const loading = ref(false), busy = ref(false), message = ref(''), keyword = ref(''), packageFile = ref(null)
const catalog = ref({}), uploads = ref({}), selected = ref(null), open = ref(false), sample = ref(''), usage = ref(null), usageNote = ref('')
const draftOpen = ref(false)
const resourceUrl = ref('')
const resources = computed(() => {
  const row = selected.value
  if (!review.value || row?.inspection?.manifest?.type !== 'collector' || !row.source) return []
  return sampleResources(sample.value, row.inspection.manifest.id, row.origin === 'ai_json_html', row.result?.check?.issues)
})
const resource = computed(() => resources.value.find(entry => entry.url === resourceUrl.value))
const responseText = computed({
  get:() => resource.value?.value ?? '',
  set(value) {
    const data = JSON.parse(sample.value)
    data.config.samples[selected.value.inspection.manifest.id][resource.value.url] = value
    sample.value = JSON.stringify(data, null, 2)
  }
})
const comparison = computed(() => {
  const row = selected.value
  if ((row?.state !== 'pending' && !row?.can_retry) || !row.sample_pages || !['ai_json_feed', 'ai_json_html'].includes(row.origin)) return null
  return articleComparison(sample.value, row.inspection?.manifest?.id, row.sample_pages, row.origin === 'ai_json_html', row.policy)
})
const review = computed(() => props.tab === 'review')
const routeLabel = computed(() => {
  const item = selected.value?.current
  if (!item) return '尚未发布'
  if (item.mode === 'activate') return '本机 ' + item.release.version
  if (item.mode === 'disable') return '已停用'
  return '尚未发布'
})
function reviewRow(row) {
    const m = row.inspection?.manifest
    return { ...row, key:row.id, name:m?.name || '上传包 ' + row.id.slice(0,8), subtitle:(row.origin === "ai_rules" ? "AI 规则 · " : row.origin === "ai_json_feed" ? "AI Python · " : row.origin === "ai_json_html" ? "AI 组合采集 · " : "") + (m?.component_id || row.id),
      version:m?.version || '—', label:labels[row.state], sha:row.sha256, hint:(row.retry_of ? '复测 · 第 ' + row.attempt + ' 次 · ' : '') + formatDateTime(row.at),
      tone:row.state === 'failed' ? 'danger' : row.state === 'tested' ? 'success' : 'info' }
}
const visible = computed(() => {
  const data = review.value ? (uploads.value.items || []).map(reviewRow) : releases(catalog.value).filter(row => row.group === props.tab).map(row => ({
    ...row, key:row.id + ':' + row.version, name:row.manifest.name, subtitle:row.id, sha:row.release.sha256,
    label:row.current?.mode === 'disable' ? '已停用' : row.status, tone:row.active ? 'success' : 'info',
    hint:row.manifest.entrypoint || row.manifest.runtime + ' · ' + row.manifest.capabilities.join(' / ')
  }))
  return data.filter(row => [row.name,row.subtitle,row.version].join(' ').toLowerCase().includes(keyword.value.trim().toLowerCase()))
})
let serial = 0, timer
async function load() {
  const id = ++serial
  if (props.enabled === false) { loading.value = false; return }
  loading.value = true
  message.value = ''
  try {
    const res = await request.get('/action/local/' + (review.value ? 'uploads' : 'catalog'))
    if (id !== serial) return
    if (review.value) {
      uploads.value = res.data
      const current = visible.value.find(item => item.id === selected.value?.id)
      if (current && open.value && (current.state !== selected.value.state || current.retry_id !== selected.value.retry_id)) await show(current)
    } else catalog.value = res.data
  } catch (e) { if (id === serial) message.value = e.message || '加载失败，请重试' }
  finally { if (id === serial) loading.value = false }
}
function restoreSample() {
  sample.value = JSON.stringify(selected.value.suggested_sample, null, 2)
  resourceUrl.value = selected.value.can_retry && resources.value[0]?.problem ? resources.value[0].url : ''
}
async function openAttempt(id) {
  const listed = visible.value.find(item => item.id === id)
  await show(listed || { id, key:id })
}
async function show(row) {
  resourceUrl.value = ''
  selected.value = row
  sample.value = ''
  usage.value = null
  open.value = true
  try {
    if (review.value) {
      const res = await request.get('/action/local/uploads/' + row.id)
      if (selected.value?.key === row.key) {
        selected.value = reviewRow(res.data)
        if (res.data.suggested_sample) restoreSample()
      }
    } else if (hasPerm(PERM.operations.action.blueprint.read)) {
      usageNote.value = '查询中…'
      const res = await request.get('/action/local/usage/' + row.id)
      if (selected.value?.key !== row.key) return
      usage.value = res.data
      usageNote.value = res.data.items.length ? '' : '未发现直接引用'
    } else usageNote.value = '无蓝图读取权限'
  } catch {
    if (review.value) ElMessage.error('读取审核详情失败，请刷新后重试')
    else usageNote.value = '使用关系读取失败，请重新打开详情'
  }
}
async function created(id) {
  keyword.value = ''
  ElMessage.success('采集器已生成，等待静态校验')
  await load()
  const row = visible.value.find(item => item.id === id)
  if (row) await show(row)
}
async function upload(event) {
  const file = event.target.files[0]
  event.target.value = ''
  if (!file || busy.value) return
  if (file.size > 8388608 || !file.name.toLowerCase().endsWith('.zip')) return ElMessage.warning('请选择不超过 8 MiB 的 ZIP')
  busy.value = true
  try {
    await request.post('/action/local/uploads', file, { headers:{'Content-Type':'application/zip'} })
    keyword.value = ''
    ElMessage.success('上传成功，等待静态校验')
    await load()
  } catch (e) { message.value = e.message } finally { busy.value = false }
}
async function readSample(event) {
  const file = event.target.files[0]
  if (!file) return
  if (file.size > 1048576) return ElMessage.warning('样本不能超过 1 MiB')
  const row = selected.value
  const text = await file.text()
  if (row !== selected.value) return
  resourceUrl.value = ''
  sample.value = text
}
async function confirmAction(text, path, body) {
  if (busy.value) return
  busy.value = true
  try {
    await ElMessageBox.confirm(text, '确认操作', { confirmButtonText:'确认', cancelButtonText:'取消', type:'warning' })
    const res = await request.post('/action/local/' + path, body)
    if (body.decision === 'retry') {
      ElMessage.success('复测已提交，原记录保留')
      keyword.value = ''
      await load()
      if (open.value && selected.value?.id === res.data.retry_of) await openAttempt(res.data.id)
      return
    }
    ElMessage.success('操作已登记')
    open.value = false
    emit('updated')
    await load()
  } catch (e) {
    if (e instanceof Error) { ElMessage.error(e.message); await load() }
  } finally { busy.value = false }
}
function decide(decision) {
  const row = selected.value
  const body = { decision, sha256:row.sha }
  if (decision !== 'reject') {
    try { body.sample = sampleData(sample.value, row.inspection.manifest.type === 'collector') } catch { return ElMessage.warning('请检查 JSON 样本，采集器须留空输出，所有样本均禁止连接队列') }
  }
  if (decision === 'retry') {
    return confirmAction('确认已复核并信任 ' + row.name + ' ' + row.version + ' 的代码，使用当前脱敏样本重新试跑？将创建独立记录，不会自动发布。', 'uploads/' + row.id + '/review', body)
  }
  confirmAction(decision === 'approve' ? '确认已审查 ' + row.name + ' 的全部源文件并信任其代码？将启动独立进程试跑，不会自动发布。' : '拒绝该上传？此决定不可更改。', 'uploads/' + row.id + '/review', body)
}
function publish(operation) {
  const row = selected.value
  const action = operation === 'activate' ? (row.rollback ? '回滚至 ' : '发布 ') + row.version : operations[operation]
  const impact = operation === 'disable' ? '新行动选择该组件时将被阻止。' : '仅影响此后创建的新行动。'
  confirmAction(row.name + ' · ' + action + '？' + impact + '在途行动保持原版本。', 'publish', {
    component_id:row.id, operation, expected_revision:row.current?.revision || 0, version:row.version, sha256:row.sha
  })
}
watch([() => props.tab, () => props.enabled], () => { open.value = false; keyword.value = ''; load() })
onMounted(() => {
  load()
  timer = setInterval(() => {
    if (!document.hidden && review.value && !loading.value && uploads.value.items?.some(row => ['testing','checking'].includes(row.state))) load()
  }, 3500)
})
onUnmounted(() => { ++serial; clearInterval(timer) })
</script>

<style scoped>
.bar,.row,.actions{display:flex;align-items:center;gap:10px}
.row{justify-content:space-between}
.bar { flex-wrap: wrap; }
.bar .el-input { width: 288px; max-width: 100%; }
.bar.mobile-bar { display: grid; grid-template-columns: 1fr 1fr auto; gap: 8px; margin-bottom: 16px; }
.mobile-bar .el-input { grid-column: span 2; width: 100%; }
.mobile-bar .el-button:nth-of-type(3) { grid-column: span 2; }
.review-hint { display: flex; align-items: flex-start; gap: 8px; color: #1d4ed8; background: #eff6ff; padding: 12px 16px; border-radius: 8px; margin: 0 0 16px; }
.library > .el-alert { margin-bottom: 16px; }
.bar .el-button,.actions .el-button{margin-left:0}
small,p{color:#62758a;font-size:13px;display:block;margin:6px 0 12px}
.sheet{overflow-wrap:anywhere;color:#1f3248;padding-bottom:32px}
h2,h3,summary{font-weight:650}
h2{font-size:20px}
h3,details{margin:20px 0 10px}
summary{cursor:pointer}
pre{background:#f3f6fb;color:#25405c;white-space:pre-wrap;font:13px/1.65 monospace;padding:12px;border-radius:10px;max-height:42vh;overflow:auto}
.actions{position:sticky;bottom:0;background:white;padding:15px 0;flex-wrap:wrap;border-top:1px solid #edf1f5}
input{max-width:100%;margin-bottom:12px}
.comparison div{display:grid;grid-template-columns:145px minmax(0,1fr);gap:6px;padding:10px 0;border-top:1px solid #e6edf4}
.comparison code{white-space:normal;overflow-wrap:anywhere}
.comparison.mobile div{grid-template-columns:1fr}
.attempts{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px}
.debugger{padding:12px;background:#f0f6ff;margin:8px 0;border-radius:10px}
.debugger label{display:flex;align-items:center;gap:10px}
.debugger select{min-width:0;flex:1;padding:8px;border:1px solid #becfe3;border-radius:6px;color:#23476e}
.debugger.mobile label{display:grid;grid-template-columns:minmax(0,1fr)}
.debugger.mobile select{font-size:16px;min-height:44px;width:100%}
.warn{color:#b45309}
.deck button{display:block;background:white;padding:16px;border:1px solid #dce5ee;border-radius:14px;width:100%;text-align:left;overflow-wrap:anywhere}
.deck button > span{color:#43658b;font-size:13px}
</style>
