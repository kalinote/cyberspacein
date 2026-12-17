<template>
  <Header />
  <main class="runtime" :class="{ phone: isMobile }">
    <header class="top">
      <div><router-link to="/action/tasks">任务管理 /</router-link><h1>调度中心</h1></div>
      <div class="tools"><small v-if="!isMobile">{{ refreshed }} · 每 15 秒更新</small>
        <el-button :loading="loading" @click="refresh">刷新</el-button>
      </div>
    </header>
    <el-alert v-if="error" type="error" :title="error" :closable="false" />
    <section v-if="health.length" class="health">
      <article v-for="service in health" :key="service.label" :class="service.tone">
        <Icon :icon="service.icon" /><div><small>{{ service.label }}</small>
          <strong>{{ service.value }}</strong><span>{{ service.caption }}</span></div>
      </article>
    </section>
    <nav aria-label="调度管理">
      <button v-for="item in tabs" :key="item.id" :aria-pressed="tab === item.id" @click="tab = item.id">{{ item.title }}</button>
    </nav>
    <section v-if="tab === 'runs' && canRead" class="panel">
      <div v-if="isMobile" class="chips">
        <button v-for="item in phases" :key="item.value" :aria-pressed="phase === item.value" @click="phase = item.value">{{ item.label }}</button>
      </div>
      <form class="filters" @submit.prevent="search">
        <el-input v-model="term" clearable placeholder="行动、组件或运行 ID" aria-label="搜索运行" @clear="search" />
        <el-select v-if="!isMobile" v-model="phase" aria-label="运行阶段">
          <el-option v-for="item in phases" :key="item.value" v-bind="item" />
        </el-select>
          <el-select v-if="phase !== 'waiting'" v-model="backend" aria-label="执行平台">
          <el-option label="全部平台" value="all"/><el-option label="本机" value="local"/><el-option label="Crawlab" value="crawlab"/>
        </el-select>
        <el-button native-type="submit" type="primary">查询</el-button>
      </form>
      <p v-if="phase === 'waiting'">这里显示尚未创建组件运行的节点，执行平台将在上游输入就绪后确定。</p>
      <div v-if="isMobile" class="cards">
        <button v-for="row in rows" :key="row.id" @click="inspect(row)">
          <div class="line"><b>{{ row.action_name || row.action_id }}</b><el-tag :type="row.color">{{ row.stage }}</el-tag></div>
          <span>{{ row.component_id }} · {{ row.platform }}</span>
          <small>{{ row.error_message || formatDateTime(row.created_at) }}</small>
          <el-progress v-if="row.status === 'running'" :percentage="row.progress || 0" />
        </button>
      </div>
      <el-table v-else v-loading="loading && !rows.length" :data="rows" row-key="id" @row-click="inspect" empty-text="当前条件下没有运行记录">
        <el-table-column label="行动 / 组件" min-width="220" show-overflow-tooltip>
          <template #default="{ row }"><b>{{ row.action_name || row.action_id }}</b><small>{{ row.component_id }}</small></template>
        </el-table-column>
        <el-table-column label="执行平台" prop="platform" width="120"/>
        <el-table-column label="阶段" width="130"><template #default="{ row }"><el-tag :type="row.color">{{ row.stage }}</el-tag></template></el-table-column>
        <el-table-column label="进度" width="145"><template #default="{ row }"><el-progress :percentage="row.progress || 0" /></template></el-table-column>
        <el-table-column label="创建时间" width="185"><template #default="{ row }">{{ formatDateTime(row.created_at) }}</template></el-table-column>
        <el-table-column width="88"><template #default="{ row }"><el-button link type="primary" @click.stop="inspect(row)">详情</el-button></template></el-table-column>
      </el-table>
      <el-empty v-if="isMobile && !rows.length && !loading" description="当前条件下没有记录" />
      <footer class="tools"><el-button :disabled="page <= 1" @click="page--">上一页</el-button>
        第 {{ page }} 页<el-button :disabled="!more" @click="page++">下一页</el-button></footer>
    </section>
    <RuntimeLibrary v-else-if="canPublish" :tab="tab" :mobile="isMobile" :enabled="local?.enabled" @updated="refresh" />
    <el-empty v-else description="没有查看运行或管理制品的权限" />
    <el-drawer v-model="open" title="执行详情" :direction="isMobile ? 'btt' : 'rtl'" :size="isMobile ? '83%' : '540px'" append-to-body>
      <section v-if="selected" class="detail">
        <div class="line"><h3>{{ selected.action_name }}</h3><el-tag :type="selected.color">{{ selected.stage }}</el-tag></div>
        <p>{{ selected.component_id }} · {{ selected.platform }} {{ selected.version }}</p>
        <small>{{ selected.id }}</small>
        <el-alert v-if="selected.error_message" type="error" :closable="false" :title="selected.error_message"/>
        <template v-if="selected.output_file">
          <details v-if="isMobile" class="export-path">
            <summary>查看导出文件路径</summary>
            <p>长按复制，文件位于执行服务的 exports 目录下</p>
            <code>{{ selected.output_file }}</code>
          </details>
          <p v-else class="export-path">导出文件（相对于执行服务的 exports 目录）<br><code>{{ selected.output_file }}</code></p>
        </template>
        <el-timeline>
          <el-timeline-item v-for="entry in timeline" :key="entry[0]" :timestamp="formatDateTime(entry[1])">{{ entry[0] }}</el-timeline-item>
        </el-timeline>
        <article v-for="(site, name) in selected.collectors" :key="name">
          <b>{{ name }} · {{ site.version }}</b>
          <p>{{ selected.item_counts?.[name] ?? '—' }} 条 · {{ selected.site_seconds?.[name] ?? '—' }} 秒</p>
          <RequestUsage :stats="selected.request_stats?.[name]" :mobile="isMobile"/>
          <small>{{ site.sha256 }}</small>
        </article>
        <p v-for="item in selected.failed_sites" :key="item.name">{{ item.name }} · {{ item.diagnosis || item.error }}</p>
        <el-button v-if="hasPerm(PERM.pages.action.detail.access)" type="primary" @click="router.push('/action/' + selected.action_id)">查看原行动</el-button>
        <template v-if="selected.canLog">
          <h3>运行日志</h3><p v-if="logState">{{ logState }}</p>
          <pre v-for="(entry, i) in logs" :key="i">{{ entry.level }} · {{ entry.message }}</pre>
        </template>
      </section>
    </el-drawer>
  </main>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Icon } from '@iconify/vue'
import Header from '@/components/Header.vue'
import { useMobileViewport } from '@/composables/useMobileViewport'
import { hasPerm } from '@/utils/permissionKit'
import { PERM } from '@/utils/permissions'
import { request } from '@/utils/request'
import { formatDateTime } from '@/utils/action'
import { runStage } from '@/utils/runtimeCenter'
import { actionApi } from '@/api/action'
import { actionScheduleApi } from '@/api/actionSchedule'
import RequestUsage from './RequestUsage.vue'
import RuntimeLibrary from './RuntimeLibrary.vue'

const router = useRouter()
const { isMobile } = useMobileViewport()
const ops = PERM.operations.action
const canRead = computed(() => hasPerm(ops.instance.read))
const canPublish = computed(() => hasPerm(ops.runtimePublish))
const tabs = computed(() => [
  ...(canRead.value ? [{ id: 'runs', title: '运行监控' }] : []),
  ...(canPublish.value ? [{ id: 'components', title: '基础组件' }, { id: 'collectors', title: '采集器' }, { id: 'review', title: '上传审核' }] : [])
])
const tab = ref(tabs.value[0]?.id)
const phases = Object.entries({ problem: '异常', queued: '排队中', running: '运行中', waiting: '待调度节点', done: '已结束', all: '全部' }).map(([value,label]) => ({ value,label }))
const phase = ref(isMobile.value ? 'problem' : 'all')
const term = ref(''), keyword = ref(''), backend = ref('all'), page = ref(1), more = ref(false)
const local = ref(null), scheduler = ref(null), rows = ref([]), loading = ref(false), error = ref(''), refreshed = ref('')
const open = ref(false), selected = ref(null), logs = ref([]), logState = ref('')
const timeline = computed(() => [['创建',selected.value?.created_at],['启动',selected.value?.started_at],
  ['最后心跳',selected.value?.last_heartbeat_at],['结束',selected.value?.finished_at]].filter(entry => entry[1]))
const health = computed(() => {
  const items = []
  if (scheduler.value) items.push({ label:'行动调度器', icon:'mdi:pulse', value:scheduler.value.online ? '在线' : '离线',
    tone:scheduler.value.online ? 'good' : 'bad', caption:scheduler.value.last_scan_at ? '扫描 ' + formatDateTime(scheduler.value.last_scan_at) : '暂无扫描记录' })
  const data = local.value
  if (data) items.push({ label:'本机执行服务',icon:'mdi:server-outline', value:!data.enabled ? '未启用' : data.online ? '在线' : '离线',
    tone:!data.enabled ? '' : data.online ? 'good' : 'bad', caption:data.worker ? '并发 ' + data.worker.running + ' / ' + data.worker.capacity : '暂无心跳' })
  if (data?.enabled) items.push({ label:'本机待领取',icon:'mdi:tray-full',value:data.waiting,caption:'已派发的组件运行' })
  return isMobile.value ? items.sort((a,b) => Number(b.tone === 'bad') - Number(a.tone === 'bad')) : items
})
let serial = 0, timer
async function refresh() {
  const id = ++serial
  loading.value = true
  const reads = [
    hasPerm(ops.schedule.read) ? actionScheduleApi.getStatus() : null,
    hasPerm(ops.node.read) ? request.get('/action/local/status') : null,
    canRead.value && tab.value === 'runs' ? request.get('/action/local/runs', { phase:phase.value, keyword:keyword.value, backend:backend.value, page:page.value }) : null
  ]
  const [s,l,r] = await Promise.allSettled(reads)
  if (id !== serial) return
  scheduler.value = s.value?.data
  local.value = l.value?.data
  error.value = [s,l,r].some(item => item.status === 'rejected') ? '部分数据加载失败，请刷新重试。' : ''
  more.value = Boolean(r.value?.data.more)
  rows.value = (r.value?.data.items || []).map(row => {
    const waiting = phase.value === 'waiting'
    const stage = runStage(row, waiting)
    return { ...row, stage, platform: waiting ? '待确定' : row.execution_backend === 'local' ? '本机' : 'Crawlab',
      canLog: !waiting && hasPerm(ops.runtimeLogs),
      color: /失败|超时|过期|超期/.test(stage) ? 'danger' : row.status === 'succeeded' ? 'success' : 'primary' }
  })
  loading.value = false
  refreshed.value = new Date().toLocaleTimeString()
}
function search() {
  page.value = 1
  keyword.value = term.value.trim()
  refresh()
}
async function inspect(row) {
  selected.value = row
  open.value = true
  logs.value = []
  if (!row.canLog) return
  logState.value = '正在加载日志…'
  try {
    const response = await actionApi.getNodeLogs(row.node_instance_id, { component_run_id:row.id, limit:100 })
    if (selected.value?.id !== row.id) return
    logs.value = response.data.items
    logState.value = logs.value.length ? '' : '暂无日志'
  } catch { if (selected.value?.id === row.id) logState.value = '日志读取失败，请稍后重试' }
}
watch([phase, backend, tab], () => { page.value = 1 })
watch([phase, backend, tab, page], refresh)
onMounted(() => {
  refresh()
  timer = setInterval(() => { if (!document.hidden && !loading.value) refresh() }, 15000)
})
onUnmounted(() => { ++serial; clearInterval(timer) })
</script>

<style scoped>
.runtime{max-width:1280px;padding:32px 28px 80px;margin:auto;color:#182a42}
.top,.line,.tools,.filters,nav,.chips{display:flex;align-items:center;gap:12px}
.top,.line{justify-content:space-between}
.top a,small{color:#65768c;font-size:13px}
h1{font-weight:700;font-size:29px;margin:4px 0 0}
.health{display:flex;gap:16px;margin:22px 0;flex-wrap:wrap}
.health article{border:1px solid #dfe7ef;border-radius:14px;flex:1;padding:18px;background:white;display:flex;align-items:center;gap:16px}
.health svg{font-size:32px;color:#64748b}
.health .good svg{color:#0d9488}
.health .bad{background:#fff6f4;color:#b42318}
.health .bad svg{color:inherit}
.health strong,small,.health span{display:block}
.health strong{font-size:21px}
.health span,.cards span,.panel p{font-size:13px;color:#60758e}
nav{margin:20px 0 16px;border-bottom:1px solid #dbe4ef;gap:26px}
nav button{font-weight:600;padding:12px 0;color:#596b82;border-bottom:3px solid transparent}
nav button[aria-pressed=true]{color:#2563eb;border-color:currentColor}
.panel{padding:22px;background:white;border:1px solid #e1e8f1;border-radius:16px}
.filters{margin-bottom:16px}
.filters .el-select{max-width:170px}
.filters .el-input{max-width:380px}
footer{justify-content:flex-end;padding-top:18px;font-size:13px}
.detail{overflow-wrap:anywhere;padding-bottom:48px}
.export-path{margin:14px 0;padding:12px;background:#f3f6fb;border-radius:10px}
.export-path summary{line-height:44px;cursor:pointer}
.export-path code{user-select:all;overflow-wrap:anywhere}
.detail h3{font-size:17px;font-weight:650;margin:14px 0}
.detail .el-timeline,.detail article{margin:22px 4px}
.detail pre{white-space:pre-wrap;word-break:break-word;font-size:12px;padding:8px;background:#f3f6fb}
.phone{padding:16px 14px 100px}
.phone h1{font-size:24px}
.phone .health{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin:14px 0}
.phone .health article{padding:12px;gap:6px;align-items:start}
.phone .health article:nth-child(3){grid-column:1/-1}
.phone .health article:nth-child(3)>div{display:flex;align-items:center;gap:9px}
.phone .health svg{font-size:18px}
.phone .health span{font-size:11px}
.phone nav{gap:8px;justify-content:space-between;font-size:14px}
.phone .panel{border:0;padding:0;background:transparent}
.chips{overflow-x:auto;margin-bottom:12px;gap:6px}
.chips button{white-space:nowrap;padding:9px 13px;background:#edf2f8;border-radius:20px;font-size:13px}
.chips button[aria-pressed=true]{background:#193551;color:white}
.phone .filters{gap:6px}
.phone .filters .el-select{width:108px;flex-shrink:0}
.cards button{width:100%;display:grid;text-align:left;gap:8px;padding:16px;border:1px solid #e0e7ef;border-radius:14px;background:white;margin-bottom:10px;overflow-wrap:anywhere}
.cards small{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
</style>
