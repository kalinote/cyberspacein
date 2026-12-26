<template>
  <div>
    <Header />

    <main v-if="isMobile" class="mobile-library">
      <header class="mobile-library__heading"><h1><span class="text-blue-500">情报</span>管理中心</h1><span>跟踪目标，查看重点资料与专题</span>
        <dl class="mt-4 grid grid-cols-3 gap-2 text-center">
          <div v-for="stat in stats" :key="stat.label" class="rounded-xl bg-blue-50 py-2"><dt class="text-xs text-gray-600">{{ stat.label }}</dt><dd class="text-lg font-semibold text-blue-700">{{ stat.value ?? '—' }}</dd></div>
        </dl></header>
      <router-link class="block mb-3 p-4 bg-blue-500 rounded-xl text-white! font-semibold" to="/studio/targets">目标工作台 · 图谱与线索审核 →</router-link>
      <nav class="mobile-library__entries" aria-label="资料入口">
        <button v-for="entry in mobileEntries" :key="entry.path" :disabled="!hasPerm(entry.permission.access)" @click="router.push(entry.path)">
          <Icon :icon="entry.icon" /><strong>{{ entryLabels[entry.path] }}</strong><span>{{ entryDescriptions[entry.path] }}</span><Icon icon="mdi:arrow-top-right" class="mobile-library__entry-arrow" />
        </button>
      </nav>
      <section v-if="hasPerm(PERM.pages.target.highlights.visible)" class="mobile-library__recent" aria-labelledby="library-recent-title">
        <div class="mobile-library__section-title"><div><h2 id="library-recent-title">近期重点资料</h2><p>按原文编辑时间排序</p></div><router-link v-if="hasPerm(PERM.pages.target.highlights.access)" to="/target/highlights">查看全部<Icon icon="mdi:chevron-right" /></router-link></div>
        <div v-if="!canPreview" class="mobile-library__state" role="status">暂无查阅重点资料的权限</div>
        <div v-else-if="highlightError" class="mobile-library__state" role="alert"><Icon icon="mdi:cloud-alert-outline" /><p>{{ highlightError }}</p><el-button @click="loadHighlightPreview">重新加载</el-button></div>
        <div v-else-if="highlightLoading && !highlightItems.length" class="mobile-library__state" role="status"><el-skeleton :rows="5" animated /><p>正在加载重点资料…</p></div>
        <div v-else-if="!highlightLoading && !highlightItems.length" class="mobile-library__state" role="status"><Icon icon="mdi:star-outline" /><p>还没有重点资料</p><span>在检索结果或正文页标记重点，方便下次继续阅读。</span></div>
        <div v-else class="mobile-library__list" :aria-busy="highlightLoading"><MobileHighlightCard v-for="entity in highlightItems" :key="`${entity.entity_type}:${entity.uuid}`" :entity="entity" manageable icon-only @cancel="cancelHighlight" /></div>
      </section>
    </main>
    <main v-else>
      <section class="bg-linear-to-br from-blue-50 to-white py-12">
        <div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 grid grid-cols-1 lg:grid-cols-3 gap-8">
          <div class="lg:col-span-2">
            <h1 class="text-4xl font-bold text-gray-900 mb-4"><span class="text-blue-500">情报</span>管理中心</h1>
            <p class="text-gray-600 text-lg mb-6">围绕人物、组织和事件跟踪新线索，梳理目标之间的关系。将重点资料整理为专题，沿证据链追溯每一条判断的依据。</p>
            <div class="flex flex-wrap gap-4">
              <div v-for="stat in stats" :key="stat.label" class="bg-white rounded-xl p-4 shadow-sm border border-blue-100 flex items-center gap-3">
                <div class="w-10 h-10 rounded-lg grid place-items-center" :class="stat.color"><Icon :icon="stat.icon" class="text-xl" /></div>
                <div><p class="text-sm text-gray-500">{{ stat.label }}</p><p class="text-xl font-bold text-gray-900">{{ stat.value ?? '—' }}</p></div>
              </div>
            </div>
            <router-link to="/studio/targets" class="inline-flex items-center gap-2 mt-5 font-medium text-blue-600 hover:underline">
              <Icon icon="mdi:target" />情报目标 · 关系图谱与线索审核 →
            </router-link>
          </div>
          <div class="bg-white rounded-2xl p-6 shadow-lg border border-blue-100">
            <h2 class="text-lg font-semibold text-gray-900 mb-4">快速开展情报工作</h2>
            <nav class="space-y-3" aria-label="快速开展情报工作">
              <button v-for="(entry,index) in collections" :key="entry.path" :disabled="!hasPerm(entry.permission.access)"
                class="w-full flex items-center justify-center gap-2 py-3 rounded-lg font-medium disabled:opacity-50 transition-colors"
                :class="index === 0 ? 'bg-blue-500 text-white hover:bg-blue-600' : 'border-2 border-blue-200 text-blue-600 hover:bg-blue-50'"
                @click="router.push(entry.path)">
                <Icon :icon="entry.icon" class="text-xl" />{{ entryLabels[entry.path] }}
              </button>
            </nav>
          </div>
        </div>
      </section>
      <section v-if="canPreview" class="py-12 bg-white border-y border-gray-100">
        <div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
          <div class="flex items-center justify-between mb-8">
            <h2 class="text-2xl font-bold text-gray-900 flex items-center gap-2"><Icon icon="mdi:star-outline" class="text-blue-600" /><span>近期<span class="text-blue-500">重点资料</span></span></h2>
            <router-link class="text-sm text-blue-600" to="/target/highlights">查看全部 →</router-link>
          </div>
          <el-alert v-if="highlightError" :title="highlightError" type="error" :closable="false"><el-button link type="primary" @click="loadHighlightPreview">重新加载</el-button></el-alert>
          <el-empty v-else-if="!highlightLoading && !highlightItems.length" description="暂无重点资料" />
          <div v-else v-loading="highlightLoading" class="grid md:grid-cols-2 lg:grid-cols-3 gap-6 min-h-32">
            <MobileHighlightCard v-for="entity in highlightItems" :key="`${entity.entity_type}:${entity.uuid}`" :entity="entity" manageable icon-only @cancel="cancelHighlight" />
          </div>
        </div>
      </section>
    </main>
  </div>
</template>

<script setup>
import { computed, ref, watch, onMounted, onActivated, onDeactivated, onBeforeUnmount } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import Header from '@/components/Header.vue'
import { Icon } from '@iconify/vue'
import { useOverviewCounts } from '@/composables/useOverviewCounts'
import { wikiApi } from '@/api/wiki'
import { evidenceApi } from '@/api/evidence'
import { highlightApi } from '@/api/highlight'
import { searchApi } from '@/api/search'
import { searchCategories } from '@/utils/message'
import { safeMode } from '@/stores/safeMode'
import MobileHighlightCard from '@/components/target/MobileHighlightCard.vue'
import { useMobileViewport } from '@/composables/useMobileViewport'
import { hasPerm, hasAll } from '@/utils/permissionKit'
import { PERM } from '@/utils/permissions'
import { KNOWLEDGE_DESTINATIONS } from '@/utils/knowledgeNavigation'

defineOptions({ name: 'TargetManagement' })

const router = useRouter()
const { isMobile } = useMobileViewport()
const mobileEntries = computed(() => KNOWLEDGE_DESTINATIONS
  .filter(entry => hasPerm(entry.permission.visible))
  .map(entry => entry.path === '/evidence/chains' ? { ...entry, path: '/target/evidence' } : entry))
const collections = computed(() => mobileEntries.value.filter(entry => entry.path !== '/search'))
const entryLabels = { '/search': '情报检索', '/target/highlights': '重点实体', '/target/wiki': '专题 Wiki', '/target/evidence': '证据链' }
const entryDescriptions = { '/search': '搜索全部情报材料', '/target/highlights': '继续阅读重要线索', '/target/wiki': '查阅专题与引用', '/target/evidence': '追溯材料之间的关联' }
const canPreview = computed(() => hasAll([PERM.pages.target.access, PERM.pages.target.highlights.visible, PERM.pages.target.highlights.access, PERM.operations.search.entity.execute]))
const canReadMessages = computed(() => hasPerm(PERM.operations.content.message.read))
const highlightTotal = ref(null)
const { counts } = useOverviewCounts([
  { permission: PERM.operations.target.wiki.read, fetch: () => wikiApi.listPages({ page: 1, pageSize: 1 }), fields: { wiki: 'total' } },
  { permission: PERM.operations.evidence.chain.read, fetch: () => evidenceApi.overview(), fields: { chains: 'chains' } }
])
const stats = computed(() => [
  { label: '重点实体', icon: 'mdi:star-outline', color: 'bg-blue-100 text-blue-600', value: canPreview.value ? highlightTotal.value : null },
  { label: '专题 Wiki', icon: 'mdi:book-open-page-variant-outline', color: 'bg-green-100 text-green-600', value: counts.value.wiki },
  { label: '证据链', icon: 'mdi:graph-outline', color: 'bg-amber-100 text-amber-600', value: counts.value.chains }
])
const highlightLoading = ref(false)
const highlightItems = ref([])
const highlightError = ref('')
let previewSequence = 0
let active = true

/**
 * 获取真实重点材料预览，返回资料入口时刷新且忽略过期响应。
 * @returns {Promise<void>} 更新当前预览或显示可重试的错误状态。
 */
async function loadHighlightPreview() {
  if (!active) return
  highlightTotal.value = null
  const sequence = ++previewSequence
  if (!canPreview.value) {
    highlightItems.value = []
    highlightLoading.value = false
    return
  }
  try {
    highlightLoading.value = true
    highlightError.value = ''
    const params = {
      page: 1,
      page_size: 6,
      ...searchCategories([], canReadMessages.value),
      is_highlighted: true,
      search_mode: 'keyword',
      sort_by: 'time',
      sort_order: 'desc'
    }
    const response = await searchApi.searchEntity(params)
    if (!active || sequence !== previewSequence) return
    if (response?.code !== 0 || !response.data) throw new Error('重点资料加载失败')
    highlightTotal.value = response.data.total
    highlightItems.value = response.data.items || []
  } catch (err) {
    if (!active || sequence !== previewSequence) return
    console.error('加载重点实体预览失败:', err)
    highlightError.value = '重点资料加载失败，请重试'
    if (!isMobile.value) ElMessage.error('重点实体加载失败，请稍后重试')
    highlightItems.value = []
  } finally {
    if (sequence === previewSequence) highlightLoading.value = false
  }
}

const cancelling = new Set()

/** 取消指定资料的重点标记，成功后刷新最近六条和总数。 */
async function cancelHighlight(entity) {
  const type = String(entity.entity_type || '').toLowerCase()
  const key = type + ':' + entity.uuid
  if (!active || !canPreview.value || !hasPerm(PERM.operations.target.highlight.update)
    || !entity.uuid || !['article', 'post', 'forum', 'message'].includes(type) || cancelling.has(key)) return
  cancelling.add(key)
  entity._highlightLoading = true
  try {
    const result = await highlightApi.setHighlight(type, entity.uuid, { is_highlighted: false })
    if (!active) return
    if (result?.code !== 0) return ElMessage.error(result?.message || '取消重点失败')
    ElMessage.success('已取消重点目标')
    await loadHighlightPreview()
  } catch {
    if (active) ElMessage.error('取消重点失败，请稍后重试')
  } finally {
    cancelling.delete(key)
    entity._highlightLoading = false
  }
}

onMounted(loadHighlightPreview)
onActivated(() => { if (!active) { active = true; return loadHighlightPreview() } })
onDeactivated(() => { active = false; previewSequence++; highlightLoading.value = false; highlightItems.value = [] })
onBeforeUnmount(() => { active = false; previewSequence++ })
watch([canPreview, canReadMessages, safeMode], () => {
  highlightItems.value = []
  if (active) loadHighlightPreview()
})
</script>

<style scoped>
.mobile-library { max-width: 767px; margin: auto; padding: 24px 16px 16px; }
.mobile-library__heading { margin-bottom: 24px; }
.mobile-library__heading > p { margin: 0 0 8px; color: #2563eb; font-size: 12px; font-weight: 600; }
.mobile-library__heading h1 { margin: 0 0 8px; font-size: 28px; line-height: 1.3; color: #0f172a; font-weight: 750; }
.mobile-library__heading > span { font-size: 13px; color: #64748b; }
.mobile-library__entries { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.mobile-library__entries button { position: relative; display: flex; flex-direction: column; align-items: flex-start; min-width: 0; padding: 16px 12px; text-align: left; background: white; border: 1px solid #e2e8f0; border-radius: 16px; }
.mobile-library__entries button > svg:first-child { color: #2563eb; font-size: 24px; margin-bottom: 12px; }
.mobile-library__entries strong { font-size: 15px; color: #0f172a; margin-bottom: 5px; }
.mobile-library__entries span { font-size: 11px; line-height: 1.6; color: #64748b; overflow-wrap: anywhere; }
.mobile-library__entry-arrow { position: absolute; right: 12px; top: 17px; color: #94a3b8; font-size: 16px; }
.mobile-library__entries button:disabled { opacity: .45; }
.mobile-library__entries button:focus-visible { outline: 2px solid #2563eb; outline-offset: 2px; }
.mobile-library__recent { margin-top: 28px; }
.mobile-library__section-title { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 16px; }
.mobile-library__section-title h2 { color: #0f172a; font-size: 17px; font-weight: 700; margin: 0; }
.mobile-library__section-title p { margin: 5px 0 0; color: #94a3b8; font-size: 12px; }
.mobile-library__section-title a { display: flex; align-items: center; min-height: 44px; color: #2563eb; font-size: 12px; white-space: nowrap; }
.mobile-library__state { display: flex; flex-direction: column; align-items: center; gap: 12px; padding: 28px 16px; color: #64748b; font-size: 14px; text-align: center; border: 1px solid #e2e8f0; border-radius: 16px; background: white; }
.mobile-library__state > svg { color: #94a3b8; font-size: 34px; }
.mobile-library__state span { font-size: 12px; line-height: 1.7; }
.mobile-library__list { display: grid; gap: 12px; }
.mobile-library__list[aria-busy=true] { opacity: .6; }
</style>

