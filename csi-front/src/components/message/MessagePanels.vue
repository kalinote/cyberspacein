<template>
  <section class="panels" :class="{ mobile }">
    <template v-if="tab==='info'">
      <h2>基本<span>信息</span></h2>
      <dl v-if="mobile" class="mobile-facts">
        <template v-for="[label,value] in facts" :key="label"><dt>{{ label }}</dt><dd>{{ value }}</dd></template>
      </dl>
      <section>
        <h3>{{ info.conversation_type === 'channel' ? '频道' : '群组' }}简介</h3>
        <a v-if="info.url" :href="info.url" target="_blank" rel="noopener noreferrer">@{{ info.conversation_username }} <Icon icon="mdi:open-in-new"/></a>
        <p>{{ info.clean_content || '暂无简介' }}</p>
      </section>
      <section v-if="info.announcement"><h3>公告</h3><p>{{ info.announcement }}</p></section>
      <section v-if="info.pinned_message_ids?.length">
        <h3><Icon icon="mdi:pin-outline"/>置顶消息</h3>
        <button v-for="pin in info.pins" :key="pin.uuid" class="pin" @click="emit('locate',pin.uuid)">{{ pin.clean_content || messageKindLabel(pin.message_type) }}</button>
        <p v-if="!info.pins?.length">置顶原文未入库或不可见</p>
      </section>
      <section v-if="info.can_members || info.member_count != null">
        <h3>{{ info.conversation_type==='channel' ? '订阅概况' : '成员概况' }}<button v-if="info.can_members" @click="emit('panel','members')">查看名单 ›</button></h3>
        <p>{{ info.member_count == null ? '平台未提供总人数' : '平台人数 ' + info.member_count.toLocaleString() + ' 人' }}</p>
      </section>
      <section v-if="info.can_media">
        <h3>会话媒体<button @click="emit('panel','media')">查看全部 ›</button></h3>
        <div class="media-counts">
          <button v-for="[kind,count] in mediaCounts" :key="kind" @click="emit('panel','media')">{{ messageKindLabel(kind) }} {{ count }}</button>
          <span v-if="!mediaCounts.length">暂无媒体</span>
        </div>
      </section>
      <section v-if="selected" class="selection">
        <h3>当前消息<button @click="emit('panel','replies',selected)">回复链 ›</button></h3>
        <p>#{{ selected.message_id }} · {{ messageDate(selected.publish_at) }}</p>
        <p>{{ selected.sender_name || '未知发送者' }} · {{ messageKindLabel(selected.message_type) }}</p>
        <a v-if="selected.url" :href="selected.url" target="_blank" rel="noopener noreferrer">查看原消息 <Icon icon="mdi:open-in-new"/></a>
      </section>
      <AddToEvidenceButton v-if="mobile" :entity="{entity_type:'message',uuid:info.uuid,title:info.conversation_name,platform:'Telegram'}" />
      <button class="target" v-if="hasPerm(PERM.operations.target.highlight.update)" @click="emit('highlight')"><Icon :icon="info.highlight?'mdi:star':'mdi:star-outline'"/>{{ info.highlight ? '取消重点目标' : '设置重点目标' }}</button>
    </template>
    <template v-else-if="tab==='analysis'">
      <h2>消息<span>分析</span></h2>
      <section>
        <h3>已采集时段</h3>
        <p>{{ messageDate(info.first_at) }} 至 {{ messageDate(info.last_at) }}</p>
      </section>
      <section>
        <h3>消息类型分布</h3>
        <div class="metric" v-for="[kind,count] in sortedCounts" :key="kind">
          <div>{{ messageKindLabel(kind) }} <span>{{ count }} 条 · {{ ratio(count) }}%</span></div>
          <el-progress :percentage="ratio(count)" :show-text="false" :stroke-width="7" />
        </div>
      </section>
      <section><h3>对话情况</h3>
        <p>回复消息 {{ info.replies }} 条 · 占 {{ ratio(info.replies) }}%</p>
        <p>发言账号约 {{ info.sender_count }} 个</p>
        <small>按可见消息统计用户和机器人，频道署名不计入个人账号。统计在本地完成。</small>
      </section>
    </template>
    <template v-else>
      <h2 v-if="tab==='members'">会话<span>成员</span></h2>
      <h2 v-if="tab==='media'">会话<span>媒体</span></h2>
      <h2 v-if="tab==='replies'">回复<span>链</span></h2>
      <template v-if="tab==='members'">
        <p>{{ coverage }} · 历史记录 {{ total == null ? '未统计' : total + ' 人' }}</p>
        <small v-if="observed">最近观察 {{ messageDate(observed) }}</small>
        <el-select v-model="role" clearable placeholder="全部角色" class="my-3" @change="fetchRows(false)">
          <el-option v-for="(name,key) in roles" :key="key" :value="key" :label="name" />
        </el-select>
        <details v-for="person in items" :key="person.user_id">
          <summary>{{ person.display_name || person.username || person.user_id }} · {{ roles[person.role] || '未知' }}</summary>
          <p>ID {{ person.user_id }} {{ person.username ? '@'+person.username : '' }}</p>
          <p>{{ states[person.status] }} · 最近观察 {{ messageDate(person.last_seen_at) }}</p>
          <button v-if="canSearch" @click="emit('sender',person.user_id)">查看群内发言</button>
        </details>
      </template>
      <template v-if="tab==='media'">
        <RelatedFiles v-if="savedFiles.length" compact label="本页已归档文件" :items="savedFiles" />
        <small>已保存附件信息，点击记录定位原消息。</small>
        <el-select v-if="canSearch" v-model="kind" clearable placeholder="全部媒体" class="my-3" @change="fetchRows(false)">
          <el-option v-for="[key,count] in mediaCounts" :key="key" :value="key" :label="messageKindLabel(key)+' · '+count" />
        </el-select>
        <button class="record" v-for="row in items" :key="row.uuid" @click="emit('locate',row.uuid)">
          <span><Icon :icon="icons[row.message_type] || 'mdi:file-document-outline'"/> {{ row.media_resources[0]?.file_name || messageKindLabel(row.message_type) }} {{ fileSize(row.media_resources[0]?.size) }}</span>
          <strong>{{ row.clean_content || row.sender_name }}</strong><small>{{ messageDate(row.publish_at) }}</small>
        </button>
      </template>
      <template v-if="tab==='replies'">
        <p v-if="!selected">请选择一条消息查看回复关系。</p>
        <small v-if="incomplete">更早的引用缺失、不可见或已达回溯上限</small>
        <div class="thread">
          <button v-for="item in chain" :key="item.uuid" class="record" :class="{current:item.uuid===selected?.uuid}" @click="emit('locate',item.uuid)">
            <span>{{ item.sender_name || '未知发送者' }} · {{ messageDate(item.publish_at) }}</span>
            <strong>{{ item.clean_content || messageKindLabel(item.message_type) }}</strong>
          </button>
        </div>
        <h3 v-if="chain.length">直接回复</h3>
        <button v-for="item in items" :key="item.uuid" class="record" @click="emit('locate',item.uuid)">
          <span>{{ item.sender_name }} · {{ messageDate(item.publish_at) }}</span>
          <strong>{{ item.clean_content || messageKindLabel(item.message_type) }}</strong>
        </button>
      </template>
      <el-skeleton v-if="busy" animated :rows="3" />
      <button v-else-if="failed" @click="fetchRows(items.length>0)">加载失败，点击重试</button>
      <el-empty v-else-if="!items.length && (tab!=='replies' || selected)" :image-size="65"
        :description="tab==='replies' ? '本地暂无直接回复' : tab==='members' ? (total==null ? '尚未采集成员名单' : '没有匹配的成员') : '暂无媒体记录'" />
      <button v-if="more && !busy" class="target" @click="fetchRows(true)">加载更多</button>
    </template>
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { Icon } from '@iconify/vue'
import AddToEvidenceButton from '@/components/evidence/AddToEvidenceButton.vue'
import RelatedFiles from '@/components/files/RelatedFiles.vue'
import { useManagedFiles } from '@/composables/useManagedFiles'
import { messageApi } from '@/api/message'
import { messageKindLabel, messageDate, fileSize } from '@/utils/message'
import { PERM } from '@/utils/permissions'
import { hasPerm } from '@/utils/permissionKit'
const props = defineProps({ info: Object, facts: Array, tab: String, selected: Object, mobile: Boolean })
const emit = defineEmits(['locate','panel','sender','highlight'])
const canSearch = computed(() => hasPerm(PERM.operations.search.entity.execute))
const sortedCounts = computed(() => Object.entries(props.info.type_counts).sort((a,b) => b[1]-a[1]))
const mediaCounts = computed(() => sortedCounts.value.filter(([key]) => ['image','video','animation','audio','voice','video_note','file','sticker','link'].includes(key)))
const ratio = n => props.info.message_count ? Math.round(n * 1000 / props.info.message_count) / 10 : 0
const roles = { owner:'群主', admin:'管理员', member:'成员', restricted:'受限成员' }
const states = { active:'已观察到', left:'已退出', banned:'已封禁' }
const icons = { image:'mdi:image-outline',video:'mdi:movie-outline',audio:'mdi:music-note',voice:'mdi:microphone',link:'mdi:link' }
const scopes = { not_requested:'尚未扫描', running:'扫描中', partial:'部分可见', restricted:'名单受限', complete:'完成一次名单扫描' }
const items = ref([]), chain = ref([]), incomplete = ref(false), busy = ref(false), more = ref(false), failed = ref(false)
const { items: pageFiles } = useManagedFiles('message',
  () => props.info.can_media && props.tab === 'media' ? items.value : [], { preview: false })
const savedFiles = computed(() => pageFiles.value.filter(item => item.file))
const coverage = ref(''), total = ref(null), observed = ref(''), role = ref(''), kind = ref('')
let task = 0, page = 0

/** """仅加载当前打开的栏目，切换消息或分页时丢弃过期响应。""" */
async function fetchRows(append = false) {
  const id = ++task
  const tab = props.tab
  if (!append) {
    items.value = []
    chain.value = []
    incomplete.value = more.value = false
    page = 0
  }
  busy.value = failed.value = false
  if (['info','analysis'].includes(tab) || (tab === 'replies' && !props.selected)) return
  busy.value = true
  try {
    const cid = props.info.conversation_id
    const next = page + 1
    const { data } = await (tab === 'replies' ? messageApi.replies(props.selected.uuid, next)
      : tab === 'members' ? messageApi.members(cid, { page: next, role: role.value })
      : messageApi.stream(cid, { media:true, message_type:kind.value, before:items.value.at(-1)?.uuid }))
    if (task !== id) return
    page = next
    if (tab === 'members') {
      coverage.value = scopes[data.coverage] || '可见范围未知'
      total.value = data.total
      observed.value = data.observed_at
    } else if (tab === 'replies') {
      chain.value = data.chain
      incomplete.value = data.incomplete
    }
    more.value = tab === 'media' ? data.has_older : data.more
    items.value.push(...(tab === 'media' ? data.items.slice().reverse() : data.items || data.replies))
  } catch { if (id === task) failed.value = true }
  finally { if (id === task) busy.value = false }
}

watch([() => props.tab, () => props.tab === 'replies' ? props.selected?.uuid : null], () => fetchRows(false), { immediate:true })
</script>

<style scoped>
.panels { min-width:0; flex:1; padding:16px; overflow-y:auto; overflow-wrap:anywhere; color:#1e293b; font-size:14px; line-height:1.65 }
h2 { font-weight:700; font-size:19px; padding-bottom:10px; border-bottom:1px solid #e7ecf3; margin-bottom:6px }
h2 span,h3 svg { color:#2c82ee }
h3,.metric div,.record span,a,button,.media-counts { display:flex; align-items:center; gap:6px }
h3 { font-weight:650; margin-bottom:6px; font-size:15px; flex-wrap:wrap }
h3 button { margin-left:auto }
section section { padding:14px 0; border-bottom:1px solid #edf0f5 }
p { white-space:pre-wrap; color:#475569; margin-top:4px }
a,button { cursor:pointer; color:#2369cf; font-size:13px; font-weight:500 }
small { font-size:12px; color:#687990 }
.target { margin-top:16px; width:100%; min-height:40px; justify-content:center; border:1px solid #8bbaff; border-radius:8px }
.media-counts { flex-wrap:wrap }
.media-counts button, .pin { padding:5px 9px; border-radius:6px; background:#edf5ff }
.record,.pin { display:block; width:100%; text-align:left; padding:10px 7px; overflow-wrap:anywhere }
.record { border-bottom:1px solid #e9eef6 }
.record:hover,.target:hover,.current { background:#f0f6ff }
.record strong,.pin { display:-webkit-box; -webkit-line-clamp:3; -webkit-box-orient:vertical; overflow:hidden; font-weight:500; color:#334155 }
.record svg { flex:none; font-size:18px }
.thread { padding-left:10px; border-left:2px solid #cbe3ff; margin-bottom:16px }
.metric { margin:12px 0 }
.metric>div { justify-content:space-between }
.metric :deep(.el-progress-bar) { width:100%; flex:auto }
details { padding:12px 0; border-bottom:1px solid #e2e8f0 }
summary { cursor:pointer }
.mobile { padding:0 0 12px; max-height:70dvh; font-size:15px }
.mobile h2 { display:none }
.mobile button { min-height:44px; font-size:14px }
.mobile-facts { display:grid; grid-template-columns:auto 1fr; gap:9px 20px; font-size:14px }
.mobile-facts dd { text-align:right; color:#475569 }
</style>
