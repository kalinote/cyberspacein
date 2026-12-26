<template>
  <Header />
  <main class="catalog" :class="{ mobile: isMobile, inspecting: fileId }">
    <div v-if="!fileId || !isMobile" class="catalog-heading">
      <FunctionalPageHeader :mobile="isMobile" title-prefix="文件" title-suffix="库"
        subtitle="浏览文件，查看引用来源与归档状态" :back-handler="fileId ? closeDetail : undefined">
        <template #actions>
          <div class="catalog-head">
            <nav v-if="caps.enabled" aria-label="文件库视图">
              <button v-for="tab in tabs" :key="tab.key" :aria-pressed="view === tab.key" @click="changeView(tab.key)">
                {{ tab.name }}
              </button>
            </nav>
            <div class="commands">
              <button v-if="view !== 'maintenance'" class="icon-button" title="刷新" aria-label="刷新" @click="init">
                <el-icon><Refresh /></el-icon>
              </button>
              <button v-if="caps.upload" class="upload-btn" @click="panel = 'upload'">
                <el-icon><Upload /></el-icon>{{ isMobile ? '上传' : '上传文件' }}
              </button>
            </div>
          </div>
        </template>
      </FunctionalPageHeader>
    </div>
    <div v-if="!caps.enabled" class="empty-state">
      <el-icon><FolderOpened /></el-icon>
      <strong>{{ loadingCaps ? '正在读取文件库' : error || '文件库尚未开放' }}</strong>
      <el-button v-if="!loadingCaps" @click="init">重新检查</el-button>
    </div>
    <div class="scroll-maintenance" v-else-if="view === 'maintenance' && caps.maintenance">
      <FileMaintenance :can-control="caps.control" />
    </div>
    <template v-else>
      <section v-show="!fileId || !isMobile" class="toolbox">
        <form @submit.prevent="submit">
          <label class="search"><el-icon><Search /></el-icon>
            <input v-model="term" type="search" aria-label="搜索文件" maxlength="160" :placeholder="isMobile ? '文件名或摘要' : '原文件名开头或完整 SHA-256'" />
            <button type="submit">搜索</button>
          </label>
          <button type="button" class="filters" :class="{active: filterCount}" aria-label="筛选条件" @click="panel = 'filter'">
            <el-icon><Filter /></el-icon><span>筛选</span><b v-if="filterCount">{{ filterCount }}</b>
          </button>
          <button v-if="filterCount || appliedTerm || filters.file_type" type="button" class="reset" @click="reset">清空</button>
        </form>
        <div class="kind-controls">
          <div class="kinds" aria-label="文件分类">
            <button v-for="(label, key) in isMobile ? quickKinds : kinds" :key="key" :aria-pressed="(filters.file_type || '') === key"
              @click="apply({ ...filters, file_type: key })">{{ label }}</button>
            <label v-if="isMobile" class="more-kinds" :class="{ active: moreKinds[filters.file_type] }">
              {{ moreKinds[filters.file_type] || '更多' }}<el-icon><ArrowDown /></el-icon>
              <select aria-label="更多文件分类" :value="moreKinds[filters.file_type] ? filters.file_type : ''"
                @change="apply({ ...filters, file_type: $event.target.value })">
                <option disabled value="">更多分类</option>
                <option v-for="(label, key) in moreKinds" :key="key" :value="key">{{ label }}</option>
              </select>
            </label>
          </div>
          <div v-if="!fileId && view === 'files'" class="view-select">
            <button class="icon-button" title="网格" aria-label="网格" :aria-pressed="!list" @click="list = false"><el-icon><Grid /></el-icon></button>
            <button class="icon-button" title="列表" aria-label="列表" :aria-pressed="list" @click="list = true"><el-icon><List /></el-icon></button>
          </div>
        </div>
      </section>
      <div class="workspace">
        <div ref="scroller" v-show="!fileId || !isMobile" class="results" :class="{ narrow: fileId }">
          <div v-if="items.length" class="results-head">
            <span>{{ view === 'files' ? '文件' : '引用位置' }} · 已加载 {{ items.length }} {{ view === 'files' ? '个' : '处' }}</span>
            <span v-if="!fileId && view === 'refs' && !isMobile">包含尚未归档的来源</span>
          </div>
          <div v-if="items.length" :class="rows ? 'file-rows' : 'file-grid'">
            <button v-for="(item, idx) in items" type="button" :key="item.reference.id" class="result"
              :class="{selected: item.file && item.file.id === fileId && (view === 'files' || currentIndex === idx)}"
              :aria-label="fileName(item)" @click="select(item, idx)">
              <FileThumb v-if="active" :item="item" />
              <span class="caption">
                <strong :title="fileName(item)">{{ fileName(item) }}</strong>
                <small v-if="item.file?.is_orphan">暂无业务引用</small>
                <small v-else>{{ sourceKinds[item.reference.owner_type] }} · {{ roles[item.reference.role] || '文件' }}</small>
              </span>
              <span class="type-size">
                <span v-if="item.file">{{ fileKinds[item.file.file_type] || '其他' }} · </span>
                {{ formatBytes(item.file?.size ?? item.reference.size) }}
              </span>
              <span v-if="view === 'refs' || item.file?.status !== 'available'" class="status"
                :class="{problem: item.reference.error || item.file?.status !== 'available'}">
                {{ item.file && item.file.status !== 'available' ? fileLabels[item.file.status] :
                    item.reference.error && !item.file && item.reference.archive_status === 'archived' ? '待核对' :
                    (item.reference.error === 'confirmed_missing' ? '已确认缺失' : item.reference.error === 'not_in_inventory' ? '待核对' : archiveLabels[item.reference.archive_status]) }}
              </span>
              <small v-else-if="rows && !fileId && !isMobile">{{ fileTime(item.file.created_at) }}</small>
            </button>
          </div>
          <div v-if="!items.length || error" class="empty-state" role="status">
            <el-icon><component :is="error ? 'Warning' : loading ? 'Loading' : 'FolderOpened'" /></el-icon>
            <strong>{{ error || (loading ? '正在读取目录' : hasQuery ? '未找到匹配的记录' : view === 'files' ? '暂无可见文件' : '暂无可见引用') }}</strong>
            <span v-if="!loading && !error">{{ hasQuery ? '尝试更改筛选条件' : '只有已完成登记并且你有权查看的内容会显示在这里。' }}</span>
            <el-button v-if="error" @click="fetchPage(Boolean(items.length))">重新加载</el-button>
            <el-button v-else-if="!loading && hasQuery" @click="reset">清空条件</el-button>
          </div>
          <button v-if="cursor && !error" class="more" :disabled="loading" @click="fetchPage(true)">{{ loading ? '正在加载…' : '加载更多' }}</button>
        </div>
        <section v-if="fileId" class="inspector" aria-label="文件详情" @keydown.esc="!panel && closeDetail()">
          <div class="center">
            <div class="inspector-title">
              <button type="button" class="icon-button" aria-label="关闭详情" @click="closeDetail"><el-icon><ArrowLeft /></el-icon></button>
              <strong>{{ detail ? fileName(detail) : '文件详情' }}</strong>
              <button v-if="detail?.actions.includes('download')" class="download" type="button" @click="download">
                <el-icon><Download /></el-icon>下载
              </button>
              <button v-if="!isMobile && detail" class="icon-button" aria-label="全屏" @click="fullscreen"><el-icon><FullScreen /></el-icon></button>
            </div>
            <FilePreview v-if="detail && active" :key="detail.reference.id" :item="detail" :mobile="isMobile" />
            <div v-else class="empty-state"><strong>{{ detailError || '正在读取详情…' }}</strong>
              <el-button v-if="detailError" @click="loadDetail">重试</el-button>
            </div>
            <footer>
              <button class="icon-button" :disabled="currentIndex <= 0" aria-label="上一个文件" @click="step(-1)"><el-icon><ArrowLeft /></el-icon></button>
              <span v-if="currentIndex >= 0">{{ currentIndex + 1 }} / {{ items.length }}</span>
              <button class="icon-button" :disabled="currentIndex < 0 || (currentIndex >= items.length - 1 && !cursor)"
                aria-label="下一个文件" @click="step(1)"><el-icon><ArrowRight /></el-icon></button>
              <template v-if="isMobile && detail">
                <button class="mobile-tab" @click="showInfo('properties')"><el-icon><InfoFilled /></el-icon>属性</button>
                <button class="mobile-tab" @click="showInfo('references')"><el-icon><Link /></el-icon>来源 {{ detail.reference_count }}</button>
              </template>
            </footer>
          </div>
          <aside v-if="!isMobile && detail">
            <FileInfo :item="detail" :tab="infoTab" @references="infoTab = 'references'" />
            <DetailRightActivityRail :items="detailTabs" v-model="infoTab" />
          </aside>
        </section>
      </div>
    </template>
    <component :is="isMobile ? MobileSheet : ElDialog" v-model="panelOpen" :title="panelTitle" width="520px"
      append-to-body destroy-on-close class="file-modal">
      <FileFilters v-if="panel === 'filter'" :owners="caps.owners" :orphans="caps.orphans" :filters="filters" :references="view === 'refs'" @apply="apply" />
      <FileUploads v-if="panel === 'upload'" :mobile="isMobile" @changed="fetchPage(false)" @open="inspect" />
      <FileInfo v-if="panel === 'info' && detail" :item="detail" :tab="infoTab" @references="infoTab = 'references'" />
      <div v-if="panel === 'reference' && loose" class="loose">
        <strong>{{ fileName(loose) }}</strong>
        <p>{{ sourceKinds[loose.reference.owner_type] }} · {{ roles[loose.reference.role] }} · {{ loose.reference.error === 'confirmed_missing' ? '已确认缺失' : loose.reference.error === 'not_in_inventory' ? '目录暂无对象' : archiveLabels[loose.reference.archive_status] }}</p>
        <p>位置 {{ loose.reference.field }} · {{ loose.reference.slot }}</p>
        <p>当前没有可供读取的归档文件。</p>
        <router-link v-if="sourcePath(loose.reference) && hasPerm(loose.reference.owner_type === 'wiki' ? PERM.pages.target.wiki.access : PERM.pages.search.access)" :to="sourcePath(loose.reference)" @click="panel=''">打开来源 <el-icon><TopRight /></el-icon></router-link>
      </div>
    </component>
  </main>
</template>

<script setup>
import { computed, nextTick, onActivated, onBeforeUnmount, onDeactivated, ref, watch } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { ElDialog, ElMessage } from 'element-plus'
import Header from '@/components/Header.vue'
import FunctionalPageHeader from '@/components/page-header/FunctionalPageHeader.vue'
import MobileSheet from '@/components/mobile/MobileSheet.vue'
import DetailRightActivityRail from '@/components/detail/DetailRightActivityRail.vue'
import FileFilters from '@/components/files/FileFilters.vue'
import FileInfo from '@/components/files/FileInfo.vue'
import FileMaintenance from '@/components/files/FileMaintenance.vue'
import FilePreview from '@/components/files/FilePreview.vue'
import FileThumb from '@/components/files/FileThumb.vue'
import FileUploads from '@/components/files/FileUploads.vue'
import { useMobileViewport } from '@/composables/useMobileViewport'
import { getAuthState } from '@/stores/auth'
import { safeMode } from '@/stores/safeMode'
import { PERM } from '@/utils/permissions'
import { hasPerm } from '@/utils/permissionKit'
import { returnToPage } from '@/utils/pageBack'
import { fileApi, downloadFile } from '@/api/files'
import { fileQuery, fileTime, fileKinds, fileName, fileLabels, roles, sourceKinds, sourcePath, formatBytes, archiveLabels } from '@/utils/files'

defineOptions({ name: 'FileLibrary' })
const route = useRoute()
const router = useRouter()
const { isMobile } = useMobileViewport()
const active = ref(true)
const caps = ref({})
const loadingCaps = ref(true)
const kinds = { '': '全部', ...fileKinds }
const quickKinds = { '': '全部', image: fileKinds.image, video: fileKinds.video, audio: fileKinds.audio }
const moreKinds = Object.fromEntries(Object.entries(fileKinds).filter(([kind]) => !(kind in quickKinds)))
const tabs = computed(() => [
  { key: 'files', name: '文件' }, { key: 'refs', name: '引用' },
  ...(caps.value.maintenance ? [{ key: 'maintenance', name: '维护' }] : [])
])
const detailTabs = [
  { key: 'properties', label: '属性', icon: 'mdi:information-outline' },
  { key: 'references', label: '来源', icon: 'mdi:link-variant' }
]
const fileId = computed(() => route.name === 'files' ? route.params.fileId || '' : '')
const view = computed(() => route.query.view === 'refs' ? 'refs'
  : !fileId.value && route.query.view === 'maintenance' && caps.value.maintenance ? 'maintenance' : 'files')
const term = ref('')
const appliedTerm = ref('')
const filters = ref({})
const filterCount = computed(() => Object.entries(filters.value).filter(([k,v]) => k !== 'file_type' && v !== '' && v != null).length)
const hasQuery = computed(() => Boolean(filterCount.value || filters.value.file_type || appliedTerm.value))
const panel = ref('')
const panelOpen = computed({ get: () => Boolean(panel.value), set: value => { if (!value) panel.value = '' } })
const panelTitle = computed(() => ({ upload: '上传文件', filter: '筛选条件', reference: '引用信息',
  info: infoTab.value === 'references' ? '关联来源' : '文件属性' })[panel.value] || '文件库')
const list = ref(false)
const rows = computed(() => Boolean(fileId.value || list.value || view.value === 'refs'))
const scroller = ref(null)
const items = ref([])
const loose = ref(null)
const detail = ref(null)
const cursor = ref(null)
const loading = ref(false)
const error = ref('')
const detailError = ref('')
const infoTab = ref('properties')
const selected = ref('')
const currentIndex = computed(() => {
  const hit = items.value.findIndex(i => i.reference.id === selected.value && i.file?.id === fileId.value)
  return hit >= 0 ? hit : items.value.findIndex(i => i.file?.id === fileId.value)
})
let lookup = 0
let request = 0
let controller
let scrollY = 0
let generation = 0

/** """按游标加载已授权结果，取消旧查询并忽略过时响应。""" */
async function fetchPage(append = false) {
  if (!active.value || view.value === 'maintenance' || !caps.value.enabled || (append && loading.value)) return
  controller?.abort()
  controller = new AbortController()
  const current = ++request
  loading.value = true
  error.value = ''
  if (!append) {
    items.value = []
    cursor.value = null
    scroller.value?.scrollTo(0, 0)
  }
  try {
    const data = fileQuery(filters.value, appliedTerm.value)
    const response = await fileApi.search({ ...data, cursor: cursor.value, limit: 36 }, view.value === 'refs', controller.signal)
    if (current !== request) return
    items.value.push(...response.data.items)
    cursor.value = response.data.cursor
  } catch (e) {
    if (current === request) error.value = e.message || '文件检索暂不可用'
  } finally { if (current === request) loading.value = false }
}

/** """按路由复核当前文件。刷新、相邻切换和历史回退共用一个入口。""" */
async function loadDetail() {
  const id = fileId.value
  const n = ++lookup
  detail.value = null
  detailError.value = ''
  if (!active.value || !id || !caps.value.enabled) return
  try {
    const { data } = await fileApi.detail(id)
    if (n === lookup && id === fileId.value) detail.value = data
  } catch (e) {
    if (n === lookup) detailError.value = e.message || '无法查看文件'
  }
}

/** """恢复页面时重新核实权限，旧的对象 URL 不跨页面存留。""" */
async function init() {
  const n = ++generation
  loadingCaps.value = true
  try {
    const { data } = await fileApi.capabilities()
    if (n !== generation || !active.value) return
    caps.value = data
    if (!data.enabled) return
    await Promise.all([fetchPage(), loadDetail()])
    await nextTick()
    if (scroller.value && scrollY && !fileId.value) scroller.value.scrollTop = scrollY
  } catch (e) {
    if (n === generation) { caps.value = {}; error.value = e.message || '文件库暂不可用' }
  } finally { if (n === generation) loadingCaps.value = false }
}

/** """切换到新结果时关闭旧选中状态，检索词只在当前登录界面保存。""" */
async function submit() {
  appliedTerm.value = term.value
  scrollY = 0
  if (fileId.value) await router.replace({ path: '/files', query: route.query })
  await fetchPage()
}

/** """校验复合条件后更新结果。""" */
function apply(values) {
  try { fileQuery(values, term.value) }
  catch (e) { return ElMessage.warning(e.message) }
  filters.value = values
  panel.value = ''
  submit()
}

/** """清空文件名和附加筛选。""" */
function reset() {
  term.value = ''
  apply({})
}

/** """切换文件、位置与维护视图，移除不适用于新列表的条件。""" */
function changeView(next) {
  if (view.value === next && !fileId.value) return
  panel.value = ''
  scrollY = 0
  router.push({ path: '/files', query: next === 'files' ? {} : { view: next } })
}

/** """已归档条目打开预览，未归档只展示来源和状态。""" */
function select(item) {
  selected.value = item.reference.id
  if (item.file) inspect(item.file.id)
  else { loose.value = item; panel.value = 'reference' }
}

/** """首次打开保留返回点，相邻切换仅替换详情路由。""" */
function inspect(id) {
  panel.value = ''
  if (!fileId.value) scrollY = scroller.value?.scrollTop || 0
  const target = { path: '/files/' + id, query: route.query }
  if (fileId.value === id) return
  if (fileId.value) router.replace(target)
  else router.push(target)
}

/** """优先返回保留滚动位置的列表，直接打开文件时回文件库。""" */
function closeDetail() {
  returnToPage(router, hasPerm)
}

/** """相邻文件支持跨页继续浏览，引用视图跳过没有文件的记录。""" */
async function step(direction) {
  let i = currentIndex.value + direction
  while (i >= 0) {
    if (i >= items.value.length) {
      if (!cursor.value || loading.value) return
      await fetchPage(true)
      if (error.value || i >= items.value.length) return
    }
    if (items.value[i].file) {
      select(items.value[i])
      await nextTick()
      scroller.value?.querySelector('.selected')?.scrollIntoView({ block: 'nearest' })
      return
    }
    i += direction
  }
}

/** """移动端以底部面板展示文件属性和来源。""" */
function showInfo(tab) {
  infoTab.value = tab
  panel.value = 'info'
}

/** """仅在主动操作时获取原件下载授权。""" */
async function download() {
  try { await downloadFile(detail.value) }
  catch (e) { ElMessage.warning(e.message || '下载暂不可用') }
}

/** """用浏览器原生全屏保留现有播放器。""" */
async function fullscreen(event) {
  const area = event.currentTarget.closest('.center')
  try {
    if (document.fullscreenElement) await document.exitFullscreen()
    else await area.requestFullscreen()
  } catch { ElMessage.info('当前浏览器不支持全屏') }
}

/** """离开文件库时释放预览及迟到请求，不复用已失效的权限结果。""" */
function deactivate() {
  generation++
  request++
  lookup++
  controller?.abort()
  active.value = false
  panel.value = ''
  items.value = []
  detail.value = null
  loose.value = null
}

watch(fileId, async id => {
  if (!active.value || route.name !== 'files') return
  panel.value = ''
  await loadDetail()
  await nextTick()
  if (!id && scroller.value) {
    scroller.value.scrollTop = scrollY
    scroller.value.querySelectorAll('.result')[items.value.findIndex(item => item.reference.id === selected.value)]?.focus({ preventScroll: true })
  } else if (id && isMobile.value) {
    document.querySelector('.catalog .inspector-title .icon-button')?.focus({ preventScroll: true })
  }
})
watch(view, () => {
  if (active.value && route.name === 'files' && !loadingCaps.value) {
    const { status, archive_status, is_orphan, ...rest } = filters.value
    filters.value = rest
    fetchPage()
  }
})
watch([safeMode, () => getAuthState().authorizationVersion], () => {
  if (!active.value) return
  deactivate()
  active.value = true
  scrollY = 0
  init()
}, { flush: 'sync' })
onActivated(() => { active.value = true; init() })
onDeactivated(deactivate)
onBeforeUnmount(deactivate)
</script>

<style scoped>
.catalog { --line: #e0e7f1; --muted: #6b7c94; --blue: #2364d9; color: #1b2b43; background: #f5f8fc; height: calc(100dvh - 65px); display: flex; flex-direction: column; padding: 0 clamp(18px,3.3vw,58px) 24px; font-size: 14px; }
.catalog button { cursor: pointer; font: inherit; transition: background .15s; }
.catalog button:disabled { opacity: .45; cursor: default; }
button:focus-visible { outline: 2px solid #6096ea; outline-offset: 2px; }
.catalog-head,.commands,.toolbox form,.search,.filters,.kind-controls,.view-select,.results-head,.inspector-title,.download,.inspector footer,.mobile-tab { display: flex; align-items: center; }
.catalog-heading { flex: none; margin: 0 calc(-1 * clamp(18px,3.3vw,58px)) 18px; }
.catalog-head { flex: 1; gap: 18px; }
.catalog-head nav,.view-select { display: inline-flex; gap: 2px; background: #e9eff7; padding: 3px; border-radius: 9px; }
.catalog-head nav button { padding: 6px 20px; color: #516581; border-radius: 7px; font-weight: 500; }
.catalog-head nav button[aria-pressed=true],.view-select button[aria-pressed=true] { color: var(--blue); background: white; box-shadow: 0 1px 4px #3341551a; }
.commands { margin-left: auto; gap: 10px; }
.icon-button { flex-shrink: 0; width: 36px; height: 36px; border-radius: 8px; display: inline-grid; place-items: center; color: #617590; }
.icon-button i,.mobile-tab i,.filters i,.search i,.download i { font-size: 17px; }
.icon-button:hover:not(:disabled),.filters:hover,.filters.active { color: var(--blue); background: #edf4ff; }
.commands .icon-button,.filters { background: white; border: 1px solid #d9e2ee; }
.upload-btn { background: #2766db; color: white; display: inline-flex; align-items: center; gap: 6px; height: 36px; padding: 0 15px; border-radius: 8px; box-shadow: 0 2px 5px #2563eb18; }
.upload-btn:hover { background: #1955ca; }
.toolbox { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; padding: 14px 18px; background: white; border: 1px solid var(--line); border-radius: 13px 13px 0 0; }
.toolbox form { gap: 8px; flex: 1; min-width: 320px; }
.search { flex: 1; max-width: 480px; padding: 0 5px 0 11px; gap: 10px; color: #8194ac; background: #f7f9fc; border: 1px solid #dbe4ef; border-radius: 8px; height: 38px; }
.search input { min-width: 0; color: #142a45; outline: none; flex: 1; }
.search:focus-within { border-color: #6e9cf3; background: #fff; }
.search button,.reset { flex-shrink: 0; color: var(--blue); padding: 4px 6px; }
.filters { color: #465a75; border-radius: 8px; gap: 5px; height: 38px; padding-inline: 12px; }
.filters b { font-size: 12px; }
.kind-controls { justify-content: space-between; gap: 11px; }
.kinds { display: flex; gap: 2px; overflow: auto; scrollbar-width: none; }
.kinds button { font-size: 13px; white-space: nowrap; padding: 7px 10px; color: #556984; border-radius: 6px; }
.kinds button[aria-pressed=true],.kinds button:hover { background: #edf4ff; color: #205fd4; }
.view-select { flex-shrink: 0; background: #f0f3f8; }
.view-select button { width: 30px; height: 29px; border-radius: 5px; }
.workspace { flex: 1; min-height: 0; display: flex; border: 1px solid var(--line); border-top: 0; overflow: hidden; background: white; border-radius: 0 0 13px 13px; }
.results { flex: 1; min-width: 0; overflow: auto; padding: 0 20px 22px; scrollbar-width: thin; }
.results-head { justify-content: space-between; color: var(--muted); font-size: 12px; padding: 14px 0; }
.file-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(195px,1fr)); gap: 16px; }
.result { width: 100%; display: flex; text-align: left; align-items: center; min-width: 0; color: #273952; }
.result:hover,.result.selected { background: #f2f7ff; border-color: #77a6f7; }
.result.selected { box-shadow: inset 3px 0 0 var(--blue); }
.file-grid .result { flex-direction: column; align-items: stretch; border: 1px solid var(--line); border-radius: 11px; overflow: hidden; }
.file-grid .result:hover { border-color: #9dbef9; }
.file-grid .file-thumb { aspect-ratio: 16 / 10; }
.caption { display: flex; flex-direction: column; min-width: 0; gap: 4px; flex: 1; }
.file-grid .caption { padding: 12px 12px 0; }
.caption strong,.inspector-title strong { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; font-weight: 550; }
.result small,.type-size { color: var(--muted); font-size: 12px; }
.file-grid .type-size { padding: 3px 12px 11px; }
.file-rows .result { padding: 11px 8px; gap: 15px; border-bottom: 1px solid #edf1f6; }
.file-rows .file-thumb { height: 48px; width: 66px; border-radius: 6px; font-size: 21px; flex-shrink: 0; }
.file-rows .type-size { width: 150px; }
.file-rows .status { min-width: 86px; text-align: center; font-size: 12px; }
.status { color: #047857; }
.problem { color: #b45309; }
.results.narrow { width: clamp(195px,21vw,304px); flex: none; border-right: 1px solid var(--line); padding: 0; }
.narrow .result { gap: 9px; padding: 12px; }
.narrow .results-head { padding: 14px 12px; }
.narrow .file-thumb { width: 54px; height: 44px; }
.narrow .type-size,.narrow .status { display: none; }
.more { margin: 22px auto 0; display: block; padding: 9px 22px; color: var(--blue); border: 1px solid var(--line); border-radius: 8px; }
.empty-state { display: grid; flex: 1; place-content: center; justify-items: center; gap: 14px; color: var(--muted); min-height: 210px; height: 100%; text-align: center; padding: 24px; }
.empty-state i { color: #94aed5; font-size: 42px; }
.empty-state strong { color: #334b6c; font-size: 16px; }
.inspector { display: flex; flex: 1; min-width: 0; }
.center { display: flex; flex: 1; flex-direction: column; min-width: 0; background: white; }
.inspector-title, .center footer { gap: 8px; min-height: 54px; padding: 5px 12px; }
.inspector-title strong { flex: 1; }
.download,.mobile-tab { gap: 5px; padding: 8px; color: var(--blue); }
.center footer { justify-content: center; font-size: 13px; color: #576d8d; }
aside { display: flex; width: clamp(280px,24vw,385px); border-left: 1px solid var(--line); }
aside .file-info { width: 100%; padding: 20px; overflow-y: auto; scrollbar-width: thin; }
aside :deep(.detail-activity-label) { display: block; font-size: 11px; }
aside :deep(.detail-activity-rail button) { flex-direction: column; gap: 3px; height: 54px; }
.loose { display: grid; gap: 12px; overflow-wrap: anywhere; }
.loose a { color: #2364d9; }
.scroll-maintenance { overflow: auto; flex: 1; }
@media(min-width:768px) and (max-width:1023px) {
  .catalog { height: calc(100dvh - 114px); }
  .catalog-head { flex: none; gap: 10px; }
  .catalog-head nav button { padding-inline: 12px; }
  .toolbox form,.kind-controls { width: 100%; }
  .inspecting .results { display: none; }
}
@media(max-width:767px) {
  .catalog { height: calc(var(--mobile-viewport-height,100dvh) - var(--mobile-header-height) - var(--mobile-nav-height)); padding: 0; }
  .catalog-head { padding: 12px 14px; gap: 8px; background: white; }
  .catalog-heading { margin: 0; }
  .catalog-head nav button { padding: 8px clamp(8px, calc(16vw - 42px), 14px); white-space: nowrap; }
  .commands { gap: 4px; }
  .commands .icon-button { border: 0; }
  .upload-btn { padding: 0 10px; height: 39px; white-space: nowrap; }
  .toolbox { display: block; padding: 0 14px 9px; border: 0; border-bottom: 1px solid var(--line); border-radius: 0; }
  .toolbox form { width: 100%; min-width: 0; }
  .filters,.search { height: 43px; }
  .search { min-width: 0; }
  .filters span { display: none; }
  .filters { padding: 0 10px; }
  .kind-controls { margin-top: 10px; gap: 6px; }
  .kinds { flex: 1; justify-content: space-between; max-width: 345px; }
  .kinds button,.more-kinds { padding: 9px clamp(4px,1.6vw,12px); font-size: 14px; }
  .more-kinds { display: flex; gap: 3px; align-items: center; position: relative; color: #556984; white-space: nowrap; }
  .more-kinds select { position: absolute; inset: 0; width: 100%; opacity: 0; }
  .more-kinds.active,.more-kinds:focus-within { background: #edf4ff; color: #205fd4; border-radius: 6px; }
  .view-select button { height: 32px; }
  .workspace { background: transparent; border: 0; border-radius: 0; }
  .results { padding: 0 13px 22px; }
  .file-grid { grid-template-columns: repeat(2,minmax(0,1fr)); gap: 10px; }
  .file-grid .result { background: white; }
  .file-grid .caption { padding: 10px 9px 0; }
  .file-grid .type-size { padding: 3px 9px 10px; }
  .file-rows .result { flex-wrap: wrap; gap: 8px; background: white; padding: 12px 10px; }
  .file-rows .type-size { display: none; }
  .file-rows .status { min-width: 0; }
  .inspector { position: fixed; inset-inline: 0; top: var(--mobile-viewport-top,0px); height: var(--mobile-viewport-height,100dvh); z-index: 1000; }
  .center { background: #080e18; color: #f0f6ff; }
  .center .icon-button,.center .download,.mobile-tab,.center footer,.center .empty-state strong { color: #f0f6ff; }
  .center .icon-button { width: 42px; height: 42px; }
  .center .icon-button:hover { background: #26303d; }
  .center footer { gap: 4px; padding-bottom: calc(12px + env(safe-area-inset-bottom)); }
  .inspector-title { padding-top: calc(12px + env(safe-area-inset-top)); }
  .scroll-maintenance { padding: 0 14px; }
}
</style>
