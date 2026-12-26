<template>
  <component
    :is="isMobile ? MobileTaskLayout : ConfigCenterLayout"
    v-model="tab"
    title-prefix="调度"
    title-suffix="中心"
    subtitle="监控行动执行，管理基础组件与采集器"
    sidebar-title="调度管理"
    :nav-items="tabs"
    :back-handler="backToTasks"
    class="runtime-center"
  >
    <template #heading>
      <div class="flex items-center justify-between">
        <h1>调度中心</h1>
        <el-button link type="primary" @click="backToTasks">
          <Icon icon="mdi:arrow-left" class="mr-1" />任务管理
        </el-button>
      </div>
      <details v-if="health.length" class="mobile-health">
        <summary class="mobile-action-metrics" aria-label="查看服务状态详情">
          <div v-for="service in health" :key="service.label" :class="service.tone">
            <span>{{ service.short }}</span>
            <strong>{{ service.value }}</strong>
          </div>
        </summary>
        <p v-for="service in health" :key="service.label">{{ service.label }} · {{ service.caption }}</p>
        <p>{{ refreshed }} 更新 · 每 15 秒自动刷新</p>
      </details>
    </template>

    <template #actions>
      <div class="health flex items-center gap-3">
        <div v-for="service in health" :key="service.label" :class="service.tone"
          class="flex items-center gap-3 bg-white rounded-lg border border-blue-100 shadow-sm px-4 py-2">
          <Icon :icon="service.icon" class="text-blue-600 text-xl" />
          <div>
            <p class="text-xs text-gray-500">{{ service.label }}</p>
            <strong class="text-lg font-bold text-gray-900">{{ service.value }}</strong>
            <p class="text-xs text-gray-500">{{ service.caption }}</p>
          </div>
        </div>
      </div>
    </template>

    <template #toolbar>
      <div :class="isMobile ? '' : 'runtime-toolbar bg-white px-6 py-4 border-b border-gray-200'">
        <div v-if="!isMobile && currentTab" class="flex items-center gap-3 shrink-0">
          <Icon :icon="currentTab.icon" class="text-2xl text-blue-600" />
          <h2 class="text-xl font-bold text-gray-900">{{ currentTab.label }}</h2>
        </div>
        <form v-if="tab === 'runs' && canRead" :class="[isMobile ? 'mobile-filters' : 'desktop-filters', { waiting: phase === 'waiting' }]" @submit.prevent="search">
          <el-input v-model="term" clearable placeholder="搜索行动、组件或运行 ID" aria-label="搜索运行" @clear="search">
            <template #prefix><Icon icon="mdi:magnify" class="text-gray-400" /></template>
          </el-input>
          <el-select v-model="phase" aria-label="运行阶段">
            <el-option v-for="item in phases" :key="item.value" :label="item.value === 'all' ? '全部阶段' : item.label" :value="item.value" />
          </el-select>
          <el-select v-if="phase !== 'waiting'" v-model="backend" aria-label="执行平台">
            <el-option label="全部平台" value="all" />
            <el-option label="本机" value="local" />
            <el-option label="历史记录" value="historical" />
          </el-select>
          <el-button native-type="submit" type="primary">查询</el-button>
          <el-tooltip :content="refreshed ? refreshed + ' 更新，每 15 秒自动刷新' : '刷新运行记录'" :disabled="isMobile">
            <el-button :loading="loading" aria-label="刷新运行记录" @click="refresh">
              <Icon v-if="!loading" icon="mdi:refresh" class="text-lg" />
            </el-button>
          </el-tooltip>
        </form>
        <div v-else-if="canPublish" id="runtime-library-tools"></div>
      </div>
    </template>

    <el-alert v-if="error" type="error" :title="error" show-icon :closable="false" class="mb-4" />
    <section v-if="tab === 'runs' && canRead" ref="runList" class="scroll-mt-16 md:scroll-mt-6">
      <el-alert v-if="phase === 'waiting'" type="info" show-icon :closable="false" class="mb-4"
        title="待调度节点尚未创建组件运行，上游输入就绪后将确定执行平台。" />
      <div v-if="isMobile" v-loading="loading && !rows.length" class="mobile-action-list">
        <button v-for="row in rows" :key="row.id" type="button" class="run-card" @click="inspect(row)">
          <div class="line">
            <b>{{ row.action_name || row.action_id }}</b>
            <el-tag :type="row.color" size="small">{{ row.stage }}</el-tag>
          </div>
          <span class="font-mono">{{ row.component_id }}</span>
          <small v-if="row.error_message" class="text-red-600 line-clamp-2">{{ row.error_message }}</small>
          <el-progress v-if="row.status === 'running'" :percentage="row.progress || 0" />
          <div class="flex items-center gap-2 text-xs text-gray-500">
            {{ row.platform }} · {{ formatDateTime(row.created_at) }}
            <Icon icon="mdi:chevron-right" class="ml-auto text-lg" />
          </div>
        </button>
        <el-empty v-if="!rows.length && !loading && !error" description="当前条件下没有运行记录" :image-size="72" />
      </div>
      <div v-else v-loading="loading && !rows.length" element-loading-text="加载中..." class="space-y-4 min-h-50">
        <RuntimeRecordCard
          v-for="row in rows" :key="row.id"
          :icon="phase === 'waiting' ? 'mdi:clock-outline' : 'mdi:monitor-dashboard'"
          :title="row.action_name || row.action_id" :status="row.stage" :tone="row.color"
          action="查看详情" @open="inspect(row)"
        >
          <template #description>
            <div v-if="row.error_message" class="text-sm text-red-600 line-clamp-2 mb-2">{{ row.error_message }}</div>
          </template>
          <div class="flex items-center gap-2 min-w-0">
            <Icon icon="mdi:cube-outline" class="text-cyan-500 shrink-0" />
            <span class="text-gray-600 shrink-0">{{ phase === 'waiting' ? '节点' : '组件 ID' }}</span>
            <span :class="{ 'font-mono': phase !== 'waiting' }">{{ row.component_id || '—' }}</span>
          </div>
          <div class="flex items-center gap-2">
            <Icon icon="mdi:server-outline" class="text-purple-500" />
            <span class="text-gray-600">执行平台</span>{{ row.platform }}
          </div>
          <div class="flex items-center gap-2">
            <Icon icon="mdi:progress-clock" class="text-orange-500" />
            <span class="text-gray-600">进度</span>
            <el-progress v-if="row.status === 'running'" class="w-36" :percentage="row.progress || 0" />
            <span v-else>{{ row.progress || 0 }}%</span>
          </div>
          <div class="flex items-center gap-2">
            <Icon icon="mdi:clock-outline" class="text-gray-500" />
            <span class="text-gray-600">创建时间</span>{{ formatDateTime(row.created_at) }}
          </div>
        </RuntimeRecordCard>
        <el-empty v-if="!rows.length && !loading && !error" description="当前条件下没有运行记录" />
      </div>
      <footer v-if="rows.length || page > 1" class="flex items-center gap-4 mt-5 text-sm text-gray-600"
        :class="isMobile ? 'justify-between' : 'justify-center'">
        <el-button :disabled="page <= 1" @click="page--">上一页</el-button>
        第 {{ page }} 页
        <el-button :disabled="!more" @click="page++">下一页</el-button>
      </footer>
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
          <section class="tg-progress" v-if="name === 'telegram' && sync">
            <strong>{{ modes[sync.mode] || '同步' }}{{ sync.scope ? sync.scope === 'admins' ? ' · 管理员' : ' · 普通名单' : '' }}</strong>
            <small v-if="!sync.same_action">同一范围的最近一次回执</small>
            <dl>
              <div v-for="[label,value] in [['已接收',sync.received],['已入库',sync.persisted],['待处理',sync.pending]]" :key="label">
                <dt>{{ label }}</dt><dd>{{ value }}</dd>
              </div>
            </dl>
            <small>以上按分项统计，含会话、消息、用户和成员关系。</small>
            <p v-if="sync.bounds.low != null">已完成边界 {{ sync.bounds.low }} <span v-if="sync.bounds.high != null">· 本轮上界 {{ sync.bounds.high }}</span></p>
            <p v-if="sync.bounds.before && !sync.bounds.done">续读位置 #{{ sync.bounds.before }} 之前</p>
            <p v-if="sync.bounds.checked != null">本轮已复查 {{ sync.bounds.checked }} 条 · 未返回 {{ sync.bounds.gaps }} 条</p>
            <p v-if="sync.unique != null">
              {{ ['hidden','permission','restricted','repeated'].includes(sync.reason) ? '上次可见' : '本轮去重' }} {{ sync.unique }} 人
              <span v-if="sync.bounds.offset"> · 续读偏移 {{ sync.bounds.offset }}</span>
            </p>
            <p>上次成功 {{ sync.last_success_at ? messageDate(sync.last_success_at) : '暂无' }}</p>
            <p v-if="sync.reason" class="reason">{{ syncReasons[sync.reason] || '等待复核' }}{{ sync.pending ? ' · 已等待 ' + sync.age + ' 秒' : '' }}</p>
            <details v-if="sync.samples?.length" class="tg-samples">
              <summary>最近 {{ sync.samples.length }} 批回执 · 最长等待 {{ Math.max(...sync.samples.map(item => item.wait)) }} 秒</summary>
              <small>按确认时间从新到旧，分项含已撤回项，消息数不含已撤回项。</small>
              <ol :class="{ swipe: isMobile }" aria-label="同一同步范围的已确认批次">
                <li v-for="(item,i) in sync.samples.slice().reverse()" :key="i">
                  <time>{{ messageDate(item.at) }}</time>
                  <span>{{ item.items }} 项 · {{ item.messages }} 条消息</span>
                  <span :class="{ reason:item.wait >= 600 }">等待 {{ item.wait }} 秒</span>
                  <small v-if="item.gaps || item.restricted || item.suppressed" class="reason">
                    {{ [item.gaps && '未返回 ' + item.gaps + ' 条', item.restricted && '名单受限或读取失败',
                        item.suppressed && '已撤回 ' + item.suppressed + ' 项'].filter(Boolean).join(' · ') }}
                  </small>
                </li>
              </ol>
            </details>
          </section>
          <el-alert v-if="name === 'telegram' && (sync?.feedback_failed || selected.telegram?.feedback_failed)" :closable="false" title="账号反馈未确认，请核对账号状态" type="warning" />
          <template v-if="name === 'telegram' && selected.telegram">
            <p>{{ selected.telegram.verified ? '身份核验通过' : '重放待确认页' }} · {{ selected.telegram.rpc_calls }} 次客户端操作</p>
            <p v-if="selected.telegram.conversation_id">会话 ID <code>{{ selected.telegram.conversation_id }}</code></p>
            <p v-if="selected.telegram.messages != null">消息 {{ selected.telegram.messages }} 条 · {{ selected.telegram.checked != null ? '复查' : selected.telegram.exhausted ? '当前范围已读完' : '可继续读取' }}</p>
            <p v-if="selected.telegram.coverage === 'restricted'">当前名单不可见，未统计成员人数</p>
            <p v-else-if="selected.telegram.coverage">本页成员 {{ selected.telegram.members }} 人 · {{ ({complete:'完整名单',partial:'部分可见',running:'待续跑',failed:'扫描中断'})[selected.telegram.coverage] }}</p>
            <p v-if="selected.telegram.users != null && selected.telegram.coverage !== 'restricted'">用户资料 {{ selected.telegram.users }} 条</p>
            <p v-if="selected.telegram.unresolved_users">未解析 {{ selected.telegram.unresolved_users }} 人</p>
            <template v-if="selected.telegram.media_selected != null">
              <p>{{ selected.telegram.media_dry_run ? '媒体预演' : '媒体补采' }} · 选中 {{ selected.telegram.media_selected }} 处 · 归档 {{ selected.telegram.media_archived }} 处 · 已存在 {{ selected.telegram.media_existing }} 处</p>
              <p>下载 {{ formatBytes(selected.telegram.media_bytes) }} · 重试 {{ selected.telegram.media_retries }} 次 · 排除 {{ selected.telegram.media_excluded }} 处 · 待复查 {{ selected.telegram.media_stale }} 处</p>
              <p v-for="(item,i) in selected.telegram.media_results" :key="i">
                {{ item.role === 'avatar' ? '头像' : '#' + item.message_id + ' ' + messageKindLabel(item.type) }} ·
                {{ mediaReasons[item.reason] || archiveLabels[item.status] || (item.status === 'selected' ? '待补采' : '待续跑') }}
              </p>
            </template>
            <p v-else>已投递 {{ selected.item_counts?.[name] ?? 0 }} 个分项 · {{ selected.site_seconds?.[name] ?? '—' }} 秒</p>
          </template>
          <p v-else>{{ selected.item_counts?.[name] ?? '—' }} 条 · {{ selected.site_seconds?.[name] ?? '—' }} 秒</p>
          <RequestUsage v-if="name !== 'telegram'" :stats="selected.request_stats?.[name]" :mobile="isMobile"/>
          <small>{{ site.sha256 }}</small>
        </article>
        <p v-if="selected.total_stored != null">已入库 {{ selected.total_stored }} 条</p>
        <p v-for="item in selected.failed_sites" :key="item.name">{{ item.name }} · {{ item.diagnosis || item.error }}</p>
        <el-button v-if="hasPerm(PERM.pages.action.detail.access)" type="primary" @click="router.push('/action/' + selected.action_id)">查看原行动</el-button>
        <template v-if="selected.canLog">
          <h3>运行日志</h3><p v-if="logState">{{ logState }}</p>
          <pre v-for="(entry, i) in logs" :key="i">{{ entry.level }} · {{ entry.message }}</pre>
        </template>
      </section>
    </el-drawer>
  </component>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Icon } from '@iconify/vue'
import ConfigCenterLayout from '@/components/layout/ConfigCenterLayout.vue'
import MobileTaskLayout from '@/components/action/mobile/MobileTaskLayout.vue'
import '@/components/action/mobile/mobile-action.css'
import { useMobileViewport } from '@/composables/useMobileViewport'
import { hasPerm } from '@/utils/permissionKit'
import { PERM } from '@/utils/permissions'
import { request } from '@/utils/request'
import { formatDateTime } from '@/utils/action'
import { runStage } from '@/utils/runtimeCenter'
import { actionApi } from '@/api/action'
import { actionScheduleApi } from '@/api/actionSchedule'
import RequestUsage from './RequestUsage.vue'
import RuntimeRecordCard from './RuntimeRecordCard.vue'
import RuntimeLibrary from './RuntimeLibrary.vue'
import { archiveLabels, formatBytes } from '@/utils/files'
import { messageKindLabel, messageDate, syncReasons } from '@/utils/message'

const modes = { history: '历史回补', incremental: '增量追新', recheck: '旧消息复查', members: '成员扫描', refresh: '资料刷新' }
const mediaReasons = { protected:'受保护', temporary:'限时内容', permission:'无权访问', removed:'已移除', changed:'来源已变更',
  oversize:'文件超限', budget:'预算不足，待续跑', interrupted:'已中断', integrity:'完整性不符',
  network:'网络中断', reference:'临时引用失效', storage:'存储未确认' }

const router = useRouter()
const backToTasks = () => router.push('/action/tasks')
const { isMobile } = useMobileViewport()
const ops = PERM.operations.action
const canRead = computed(() => hasPerm(ops.instance.read))
const canPublish = computed(() => hasPerm(ops.runtimePublish))
const tabs = computed(() => [
  ...(canRead.value ? [{ key: 'runs', label: '运行监控', icon: 'mdi:monitor-dashboard' }] : []),
  ...(canPublish.value ? [
    { key: 'components', label: '基础组件', icon: 'mdi:cube-outline' },
    { key: 'collectors', label: '采集器', icon: 'mdi:web' },
    { key: 'review', label: '上传审核', icon: 'mdi:file-check-outline' }
  ] : [])
])
const tab = ref(tabs.value[0]?.key)
const runList = ref(null)
const currentTab = computed(() => tabs.value.find(item => item.key === tab.value))
const phases = Object.entries({ problem: '异常', queued: '排队中', running: '运行中', waiting: '待调度节点', done: '已结束', all: '全部' }).map(([value,label]) => ({ value,label }))
const phase = ref(isMobile.value ? 'problem' : 'all')
const term = ref(''), keyword = ref(''), backend = ref('all'), page = ref(1), more = ref(false)
const local = ref(null), scheduler = ref(null), rows = ref([]), loading = ref(false), error = ref(''), refreshed = ref('')
const open = ref(false), selected = ref(null), logs = ref([]), logState = ref('')
const sync = computed(() => selected.value?.sync)
const timeline = computed(() => [['创建',selected.value?.created_at],['启动',selected.value?.started_at],
  ['最后心跳',selected.value?.last_heartbeat_at],['结束',selected.value?.finished_at]].filter(entry => entry[1]))
const health = computed(() => {
  const items = []
  if (scheduler.value) items.push({ label:'行动调度器', short:'调度器', icon:'mdi:pulse', value:scheduler.value.online ? '在线' : '离线',
    tone:scheduler.value.online ? 'good' : 'bad', caption:scheduler.value.last_scan_at ? '扫描 ' + formatDateTime(scheduler.value.last_scan_at) : '暂无扫描记录' })
  const data = local.value
  if (data) items.push({ label:'本机执行服务', short:'执行器',icon:'mdi:server-outline', value:!data.enabled ? '未启用' : data.online ? '在线' : '离线',
    tone:!data.enabled ? '' : data.online ? 'good' : 'bad', caption:data.worker ? '并发 ' + data.worker.running + ' / ' + data.worker.capacity : '暂无心跳' })
  if (data?.enabled) items.push({ label:'本机待领取', short:'待领取',icon:'mdi:tray-full',value:data.waiting,caption:'已派发的组件运行' })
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
    return { ...row, stage, platform: waiting ? '待确定' : row.execution_backend === 'local' ? '本机' : '历史记录',
      canLog: !waiting && hasPerm(ops.runtimeLogs),
      color: /失败|超时|过期|超期/.test(stage) ? 'danger' : row.status === 'succeeded' ? 'success' : 'primary' }
  })
  if (open.value && selected.value) selected.value = rows.value.find(r => r.id === selected.value.id) || selected.value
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
watch(page, () => runList.value?.scrollIntoView({ block: 'start' }), { flush: 'post' })
onMounted(() => {
  refresh()
  timer = setInterval(() => { if (!document.hidden && !loading.value) refresh() }, 15000)
})
onUnmounted(() => { ++serial; clearInterval(timer) })
</script>

<style scoped>
.runtime-toolbar, .desktop-filters, .line {
  display: flex;
  align-items: center;
  gap: 12px;
}
.runtime-toolbar, .line { justify-content: space-between; }
.runtime-toolbar { flex-wrap: wrap; }
.desktop-filters { flex: 1; justify-content: flex-end; flex-wrap: wrap; }
.desktop-filters .el-input { flex: 1; min-width: 200px; max-width: 288px; }
.desktop-filters .el-select { width: 128px; }
.desktop-filters .el-button, .mobile-filters .el-button { margin-left: 0; }
.health .good { border-color: var(--color-green-100); }
.good svg, .good strong { color: var(--color-green-600); }
.health .bad { border-color: var(--color-red-200); }
.bad svg, .bad strong { color: var(--color-red-600); }
.mobile-health summary { list-style: none; cursor: pointer; grid-template-columns: repeat(auto-fit, minmax(82px, 1fr)); }
.mobile-health summary::-webkit-details-marker { display: none; }
.mobile-health p { color: #64748b; font-size: 13px; margin: 4px 0; }
.mobile-filters { display: grid; grid-template-columns: 1fr 1fr auto; gap: 8px; margin-bottom: 16px; }
.mobile-filters .el-input { grid-column: 1 / 3; }
.mobile-filters .el-button--primary { grid-column: 3; grid-row: 1; }
.mobile-filters.waiting .el-select { grid-column: 1 / 3; }
.run-card { display: grid; gap: 8px; text-align: left; padding: 16px; background: white; border: 1px solid #e2e8f0; border-radius: 14px; overflow-wrap: anywhere; }
.run-card > span { color: #64748b; font-size: 12px; }
.run-card .el-tag { flex-shrink: 0; }
@media (min-width: 768px) and (max-width: 1120px) {
  .runtime-center :deep(.config-center-body > .w-72) { width: 200px; }
  .health { gap: 6px; }
  .health > div { padding: 8px; }
  .health svg { display: none; }
  .health p { max-width: 120px; }
  .desktop-filters { flex-basis: 100%; justify-content: flex-start; gap: 8px; }
  .desktop-filters .el-select { width: 112px; }
}
.detail small { display: block; color: #64748b; font-size: 13px; }
.detail{overflow-wrap:anywhere;padding-bottom:48px}
.export-path{margin:14px 0;padding:12px;background:#f3f6fb;border-radius:10px}
.export-path summary{line-height:44px;cursor:pointer}
.export-path code{user-select:all;overflow-wrap:anywhere}
.detail h3{font-size:17px;font-weight:650;margin:14px 0}
.detail .el-timeline,.detail article{margin:22px 4px}
.detail pre{white-space:pre-wrap;word-break:break-word;font-size:12px;padding:8px;background:#f3f6fb}
.tg-progress { background:#f4f8ff; color:#334155; border-radius:10px; margin:10px 0; padding:12px; font-size:13px }
.tg-progress dl { display:grid; grid-template-columns:repeat(3,1fr); gap:6px; margin:10px 0 }
.tg-progress dl div { padding:8px; border-radius:8px; background:white }
.tg-progress dt { font-size:12px; color:#566987 }
.tg-progress dd { font-size:19px; font-weight:650 }
.tg-progress .reason { color:#945419 }
.tg-samples { margin-top:10px; border-top:1px solid #d9e5f5 }
.tg-samples summary { padding:12px 0; color:#2059ae; cursor:pointer; font-weight:600 }
.tg-samples ol { display:grid; gap:6px; max-height:230px; overflow:auto; margin-top:8px }
.tg-samples li { padding:10px; display:grid; align-items:center; gap:5px; grid-template-columns:repeat(3,auto); background:white; border-radius:8px }
.tg-samples li small { grid-column:1/-1 }
.tg-samples time { color:#526883; font-variant-numeric:tabular-nums }
.tg-samples .swipe { display:flex; scroll-snap-type:x mandatory; padding-bottom:5px }
.tg-samples .swipe li { flex:0 0 75%; scroll-snap-align:start; grid-template-columns:1fr }
.tg-samples .swipe time { font-weight:600 }
</style>
