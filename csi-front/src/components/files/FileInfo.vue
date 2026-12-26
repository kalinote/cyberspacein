<template>
  <div class="file-info">
    <template v-if="tab === 'properties'">
      <p class="info-cap">文件信息</p>
      <h2>{{ fileName(item) }}</h2>
      <div class="facts">
        <span>{{ fileKinds[file.file_type] || '未知格式' }}</span>
        <span>{{ formatBytes(file.size) }}</span>
      </div>
      <dl>
        <dt>文件状态</dt><dd>{{ fileLabels[file.status] }}</dd>
        <template v-if="file.is_orphan"><dt>关联状态</dt><dd>游离文件</dd></template>
        <dt>文件格式</dt><dd>{{ file.mime_type || file.extension || '未知' }}</dd>
        <template v-if="file.metadata.width && file.metadata.height">
          <dt>分辨率</dt><dd>{{ file.metadata.width }} × {{ file.metadata.height }}</dd>
        </template>
        <template v-if="file.metadata.duration_ms">
          <dt>时长</dt><dd>{{ (file.metadata.duration_ms / 1000).toFixed(1) }} 秒</dd>
        </template>
        <template v-if="file.metadata.codec">
          <dt>编码</dt><dd>{{ file.metadata.codec }}</dd>
        </template>
        <template v-if="file.metadata.sample_rate">
          <dt>采样率</dt><dd>{{ file.metadata.sample_rate.toLocaleString() }} Hz · {{ file.metadata.channels }} 声道</dd>
        </template>
        <template v-if="file.metadata.pages">
          <dt>页数</dt><dd>{{ file.metadata.pages }}</dd>
        </template>
        <dt>登记时间</dt><dd>{{ fileTime(file.created_at) }}</dd>
        <dt>最近核对</dt><dd>{{ fileTime(file.observed_at) }}</dd>
        <dt>完整性</dt><dd>{{ verification[file.verification_status] || '待核对' }}</dd>
        <dt>可见引用</dt><dd><button class="jump" type="button" @click="$emit('references')">
          {{ item.reference_count }} 处 · {{ item.owner_count }} 条记录 <el-icon><ArrowRight /></el-icon>
        </button></dd>
      </dl>
      <div class="digest">
        <p>文件 ID</p>
        <code>{{ file.id }}</code>
        <template v-if="file.sha256 || file.sha256_candidate">
          <p>{{ file.sha256 ? 'SHA-256' : '候选 SHA-256 · 未验算' }}</p>
          <code>{{ file.sha256 || file.sha256_candidate }}</code>
        </template>
      </div>
    </template>
    <template v-else>
      <p class="info-cap">可见引用 · {{ item.reference_count }} 处</p>
      <p v-if="file.is_orphan">当前没有生效的业务引用。原文件已保留。</p>
      <article v-for="{reference: ref} in sources" :key="ref.id">
        <div class="meta"><b>{{ sourceKinds[ref.owner_type] }}</b><span>{{ roles[ref.role] || ref.role }}</span>
          <span>{{ ref.platform }}</span></div>
        <router-link v-if="canLink(ref)" class="link" :to="sourcePath(ref)">
          {{ ref.title || sourceKinds[ref.owner_type] }} <el-icon><TopRight /></el-icon>
        </router-link>
        <strong v-else>{{ ref.title || sourceKinds[ref.owner_type] }}</strong>
        <small v-if="ref.name">{{ ref.name }}</small>
        <small v-if="ref.layer.startsWith('wiki_revision:')">历史来源 · 在页面版本记录查看修订 {{ ref.revision }}</small>
        <small v-if="ref.layer === 'edited_html'">人工修订正文</small>
        <small v-if="ref.message_id">消息 {{ ref.message_id }}</small>
        <code>{{ ref.field }} · {{ ref.slot }}</code>
      </article>
      <div v-if="failure" class="failure">来源暂时无法加载</div>
      <button v-if="cursor || failure" type="button" class="jump" :disabled="busy" @click="load">继续查看来源</button>
      <p v-if="busy" role="status">加载中…</p>
      <p v-else-if="!failure && !sources.length">暂无可用引用</p>
    </template>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { fileApi } from '@/api/files'
import { sourcePath, sourceKinds, fileKinds, roles, fileLabels, verification, fileName, fileTime, formatBytes } from '@/utils/files'
import { hasPerm } from '@/utils/permissionKit'
import { PERM } from '@/utils/permissions'

const props = defineProps({ item: Object, tab: String })
defineEmits(['references'])
const file = computed(() => props.item.file)
const sources = ref([])
const cursor = ref(null)
const busy = ref(false)
const failure = ref(false)
let generation = 0

/** """跳转到业务页面还需要页面本身的访问权限。""" */
function canLink(ref) {
  if (!sourcePath(ref)) return false
  return hasPerm(ref.owner_type === 'wiki' ? PERM.pages.target.wiki.access : PERM.pages.search.access)
}

/** """仅在打开来源标签时加载，切换文件后舍弃旧结果。""" */
async function load() {
  const request = ++generation
  failure.value = false
  busy.value = true
  try {
    const { data } = await fileApi.references(file.value.id, cursor.value)
    if (request !== generation) return
    sources.value.push(...data.items)
    cursor.value = data.cursor
  } catch { if (request === generation) failure.value = true }
  finally { if (request === generation) busy.value = false }
}
watch(() => [props.tab, file.value.id], ([tab]) => {
  generation++
  sources.value = []
  cursor.value = null
  if (tab === 'references') load()
}, { immediate: true })
</script>
<style scoped>
.file-info { font-size: 13px; color: #475569; background: white; overflow-wrap: anywhere; }
.info-cap { color: #718096; margin: 0 0 10px; font-size: 12px; }
h2 { color: #11223b; font-weight: 600; font-size: 16px; line-height: 1.55; }
.facts,.meta { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 12px; }
.facts { margin-top: 12px; }
.facts span,.meta b { background: #edf4ff; color: #2460b6; border-radius: 5px; padding: 3px 8px; font-weight: 500; }
dl { padding: 18px 0; margin: 18px 0; border-block: 1px solid #edf0f4; display: grid; grid-template-columns: 70px minmax(0, 1fr); gap: 14px; }
dt,.digest p, .meta { color: #677891; }
dd { text-align: right; color: #23344b; }
.jump { cursor: pointer; display: inline-flex; align-items: center; color: #2563eb; gap: 4px; }
.digest p { margin: 12px 0 4px; }
code { color: #455975; font-size: 12px; line-height: 1.65; word-break: break-all; }
article { padding: 14px 0; display: grid; gap: 7px; border-top: 1px solid #edf0f4; }
article small { color: #677891; font-size: 12px; }
.link,strong { font-weight: 500; color: #182b48; font-size: 14px; }
.link:hover,.link i { color: #2563eb; }
.failure { color: #b45309; }
</style>
