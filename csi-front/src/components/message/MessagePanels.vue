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
        <p v-if="info.profile_pending">当前显示消息快照。已登记资料补建，下次授权采集时更新。</p>
        <p v-else>{{ info.clean_content || '暂无简介' }}</p>
      </section>
      <section v-if="info.announcement"><h3>公告</h3><p>{{ info.announcement }}</p></section>
      <section v-if="info.related?.length">
        <h3>关联会话</h3>
        <router-link v-for="link in info.related" :key="link.kind" :to="{name:'message-detail',params:{platformKey:'telegram',conversationId:link.conversation_id}}">
          {{ relations[link.kind] }} · {{ link.name }} <Icon icon="mdi:arrow-top-right" />
        </router-link>
      </section>
      <section v-if="info.pins?.length">
        <h3><Icon icon="mdi:pin-outline"/>置顶消息</h3>
        <div v-for="pin in info.pins" :key="pin.uuid" class="pinned">
          <button class="pin" @click="emit('locate',pin.uuid)">#{{ pin.message_id }} {{ pin.clean_content || messageKindLabel(pin.message_type) }}</button>
          <button v-if="info.can_manage" @click="emit('decide',pin,info.announcement_uuid === pin.uuid ? 'unannounce' : 'announce')">
            {{ info.announcement_uuid === pin.uuid ? '取消公告标记' : '确认为公告' }}
          </button>
        </div>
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
        <p>内容判定 · {{ {safe:'安全',sensitive:'敏感'}[selected.safety] || '未判定' }}</p>
        <button v-if="canHistory" @click="emit('panel','history',selected)"><Icon icon="mdi:history"/>查看修订历史</button>
        <p>{{ selected.sender_name || '未知发送者' }} · {{ messageKindLabel(selected.message_type) }}</p>
        <a v-if="selected.url" :href="selected.url" target="_blank" rel="noopener noreferrer">查看原消息 <Icon icon="mdi:open-in-new"/></a>
      </section>
      <AddToEvidenceButton v-if="mobile && !info.profile_pending" :entity="{entity_type:'message',uuid:info.uuid,content_version:info.content_version,title:'会话资料',platform:'Telegram'}" />
      <button class="target" v-if="!info.profile_pending && hasPerm(PERM.operations.target.highlight.update)" @click="emit('highlight')"><Icon :icon="info.highlight?'mdi:star':'mdi:star-outline'"/>{{ info.highlight ? '取消重点目标' : '设置重点目标' }}</button>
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
      <template v-if="tab==='history' && canHistory">
        <h2>修订<span>历史</span></h2>
        <p v-if="!selected">先选择一条消息，查看它的历史版本。</p>
        <template v-else>
          <button class="pin" @click="emit('locate',selected.uuid)">#{{ selected.message_id }} · 定位当前消息</button>
          <p v-if="history.enabled" class="history-hint">仅列出近 {{ history.retention_days }} 天内留存的旧版，附件只保留描述。</p>
          <p v-else-if="history.enabled === false" class="history-hint">本会话未启用历史保存，仅可查看当前消息。</p>
          <section v-for="row in items" :key="row.content_version + row.replaced_at" class="version">
            <h3>{{ messageDate(row.version_at) }} <small>{{ messageKindLabel(row.message_type) }}</small></h3>
            <p>{{ row.clean_content || '此版本没有文字' }}</p>
            <small v-for="(file, index) in row.media_resources" :key="index">
              <Icon icon="mdi:paperclip"/> {{ file.file_name || messageKindLabel(file.type) }} {{ fileSize(file.size) }}
            </small>
            <small>{{ messageDate(row.replaced_at) }} 被替换</small>
          </section>
        </template>
      </template>
      <h2 v-if="tab==='members'">会话<span>成员</span></h2>
      <h2 v-if="tab==='media'">会话<span>媒体</span></h2>
      <h2 v-if="tab==='replies'">回复<span>链</span></h2>
      <template v-if="tab==='members'">
        <div class="switcher" aria-label="名单范围">
          <button v-for="[key,label] in [['all','普通名单'],['admins','管理员']]" :key="key" :aria-pressed="scope===key"
            @click="scope=key;fetchRows(false)">{{ label }}</button>
        </div>
        <dl class="counts">
          <div v-for="[label,count] in memberStats" :key="label"><dt>{{ label }}</dt><dd>{{ count == null ? '未统计' : count.toLocaleString() }}</dd></div>
        </dl>
        <div class="scan">
          <b>{{ coverage }}</b>
          <span v-if="roster.reason">{{ syncReasons[roster.reason] }}</span>
          <small v-if="roster.scan">观察轮次 {{ messageDate(roster.scan) }}</small>
          <small v-if="roster.observed_at">最近观察 {{ messageDate(roster.observed_at) }}</small>
          <small v-if="roster.last_success_at && ['restricted','failed'].includes(roster.coverage)">已保留 {{ messageDate(roster.last_success_at) }} 的结果</small>
          <small v-if="roster.completed_at && roster.completed_at !== roster.last_success_at">上次结束 {{ messageDate(roster.completed_at) }} · {{ roster.completed_unique }} 人</small>
        </div>
        <form class="people-filter" @submit.prevent="fetchRows(false)">
          <el-input clearable v-model.trim="keyword" maxlength="100" placeholder="姓名、用户名或 ID" @clear="fetchRows(false)">
            <template #append><button type="submit" aria-label="查找成员"><el-icon><Search /></el-icon></button></template>
          </el-input>
          <el-select v-model="period" @change="fetchRows(false)" aria-label="观察范围">
            <el-option label="历史记录" value="history" />
            <el-option :label="roundLabel" value="current" />
          </el-select>
          <el-select v-model="role" clearable placeholder="全部角色" @change="fetchRows(false)" aria-label="成员角色">
            <el-option v-for="(name,key) in roles" :key="key" :value="key" :label="name" />
          </el-select>
        </form>
        <button v-for="person in items" :key="person.user_id" class="person" @click="emit('person',person.user_id)">
          <span class="badge"><el-icon v-if="person.is_bot"><Service /></el-icon>{{ person.is_bot ? '' : (person.display_name || person.username || '?').slice(0,1) }}</span>
          <span><strong>{{ person.display_name || person.username || person.user_id }}</strong><small>ID {{ person.user_id }} · {{ states[person.status] || '状态未知' }}</small></span>
          <span>{{ roles[person.role] || '角色未知' }}</span><el-icon><ArrowRight /></el-icon>
        </button>
      </template>
      <template v-if="tab==='media'">
        <small>点缩略图预览，点文字定位原消息。</small>
        <el-select v-if="canSearch" v-model="kind" clearable placeholder="全部媒体" class="my-3" @change="fetchRows(false)">
          <el-option v-for="[key,count] in mediaCounts" :key="key" :value="key" :label="messageKindLabel(key)+' · '+count" />
        </el-select>
        <el-select v-model="archive" clearable placeholder="已加载记录的归档状态" class="mb-3">
          <el-option v-for="[value,label] in statuses" :key="value" :label="label" :value="value"/>
        </el-select>
        <div v-for="{row, item, status, file} in mediaRows" :key="item?.reference.id || row.uuid" class="media-record">
          <button v-if="item?.file && !item.blocked" class="media-thumb" :aria-label="'打开媒体 #' + row.message_id"
            @click="viewer.open(item)">
            <FileThumb :item="item" />
          </button>
          <button class="record" @click="emit('locate',row.uuid)">
            <span><Icon :icon="icons[row.message_type] || 'mdi:file-document-outline'"/> {{ file?.file_name || messageKindLabel(row.message_type) }} {{ fileSize(item?.file?.size || file?.size) }}</span>
            <strong>{{ row.clean_content || row.sender_name }}</strong><small>{{ archiveLabels[status] || '待核对' }} · {{ messageDate(row.publish_at) }}</small>
          </button>
        </div>
        <p v-if="!mediaRows.length && items.length && !busy">{{ more ? '当前页没有匹配项，可继续加载' : '没有匹配的媒体' }}</p>
        <MessageMediaViewer ref="viewer" :items="pageFiles" :rows="items" :mobile="mobile" />
      </template>
      <template v-if="tab==='replies'">
        <p v-if="!selected">请选择一条消息查看回复关系。</p>
        <small v-if="incomplete">{{ interruption }}</small>
        <div v-if="discussion.length" class="switcher" aria-label="讨论显示">
          <button :aria-pressed="!thread" @click="thread=false">上游与直接回复</button>
          <button :aria-pressed="thread" @click="thread=true">讨论串 · {{ discussion.length }}</button>
        </div>
        <small v-if="truncated && thread">仅列出可验证的前 200 条候选消息。</small>
        <button v-if="chain.length>1 && !incomplete" class="jump-root" @click="emit('locate',chain[0].uuid)">
          <Icon icon="mdi:source-branch"/>定位讨论根 #{{ chain[0].message_id }}
        </button>
        <div class="thread">
          <button v-for="item in thread ? discussion : chain" :key="item.uuid" class="record" :class="{current:item.uuid===selected?.uuid}" @click="emit('locate',item.uuid)">
            <span>{{ item.sender_name || '未知发送者' }} · {{ messageDate(item.publish_at) }}</span>
            <strong>{{ item.clean_content || messageKindLabel(item.message_type) }}</strong>
          </button>
        </div>
        <h3 v-if="chain.length && !thread">直接回复</h3>
        <button v-for="item in thread ? [] : items" :key="item.uuid" class="record" @click="emit('locate',item.uuid)">
          <span>{{ item.sender_name }} · {{ messageDate(item.publish_at) }}</span>
          <strong>{{ item.clean_content || messageKindLabel(item.message_type) }}</strong>
        </button>
      </template>
      <el-skeleton v-if="busy" animated :rows="3" />
      <button v-else-if="failed" @click="fetchRows(false)">加载失败，点击重新读取</button>
      <el-empty v-else-if="tab==='history' && selected && history.enabled && !items.length" :image-size="65" description="保留期内暂无可见修订" />
      <el-empty v-else-if="tab!=='history' && !thread && !items.length && (tab!=='replies' || selected)" :image-size="65"
        :description="tab==='replies' ? '本地暂无直接回复' : tab==='members' ? (roster.coverage==='restricted' ? '当前名单不可见' : roster.unique==null && !roster.total ? '此范围暂无可见名单' : '没有匹配的成员') : '暂无媒体记录'" />
      <button v-if="more && !busy && !thread" class="target" @click="fetchRows(true)">加载更多</button>
    </template>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Icon } from '@iconify/vue'
import AddToEvidenceButton from '@/components/evidence/AddToEvidenceButton.vue'
import FileThumb from '@/components/files/FileThumb.vue'
import MessageMediaViewer from './MessageMediaViewer.vue'
import { archiveLabels } from '@/utils/files'
import { useManagedFiles } from '@/composables/useManagedFiles'
import { messageApi } from '@/api/message'
import { messageKindLabel, messageDate, fileSize, memberRoles as roles, memberStates as states, syncReasons } from '@/utils/message'
import { PERM } from '@/utils/permissions'
import { hasPerm } from '@/utils/permissionKit'
const props = defineProps({ info: Object, facts: Array, tab: String, selected: Object, mobile: Boolean })
const emit = defineEmits(['locate','panel','person','decide','highlight'])
const canSearch = computed(() => hasPerm(PERM.operations.search.entity.execute))
const sortedCounts = computed(() => Object.entries(props.info.type_counts).sort((a,b) => b[1]-a[1]))
const mediaCounts = computed(() => sortedCounts.value.filter(([key]) => ['image','video','animation','audio','voice','video_note','file','sticker','link'].includes(key)))
const ratio = n => props.info.message_count ? Math.round(n * 1000 / props.info.message_count) / 10 : 0
const relations = { linked_conversation_id:'关联讨论', migrated_from_conversation_id:'迁移自', migrated_to_conversation_id:'已升级为' }
const discussion = ref([]), thread = ref(false), truncated = ref(false), interruption = ref('')
const icons = { image:'mdi:image-outline',video:'mdi:movie-outline',audio:'mdi:music-note',voice:'mdi:microphone',link:'mdi:link' }
const scopes = { not_requested:'尚未扫描', running:'扫描中', partial:'部分可见', restricted:'名单受限', complete:'名单完整', failed:'扫描中断' }
const items = ref([]), chain = ref([]), incomplete = ref(false), busy = ref(false), more = ref(false), failed = ref(false)
const { items: pageFiles } = useManagedFiles('message',
  () => props.info.can_media && props.tab === 'media' ? items.value : [], { preview: false })
const archive = ref(''), viewer = ref(null)
const loaded = computed(() => {
  if (props.tab !== 'media') return []
  const slots = new Map(pageFiles.value.map(item => [item.reference.owner_id + ':' + item.reference.slot, item]))
  return items.value.flatMap(row => (row.media_resources?.length ? row.media_resources : [null]).map((file, n) => {
    const item = slots.get(row.uuid + ':[' + n + ']')
    const status = item?.reference.archive_status || (row.message_type === 'link' ? 'external' : 'metadata_only')
    return { item, row, file, status }
  }))
})
const statuses = computed(() => Object.entries(archiveLabels).filter(([key]) => key === archive.value || loaded.value.some(item => item.status === key)))
const mediaRows = computed(() => loaded.value.filter(item => !archive.value || item.status === archive.value))
const roster = ref({}), role = ref(''), kind = ref(''), keyword = ref(''), scope = ref('all'), period = ref('history')
const coverage = computed(() => scopes[roster.value.coverage] || '正在核实')
const roundLabel = computed(() => ['restricted','failed'].includes(roster.value.coverage) ? '上次可见' : '本轮可见')
const memberStats = computed(() => [
  ['平台人数',props.info.member_count], [roundLabel.value,roster.value.unique],
  ['历史观察',roster.value.total], ['发言人数',props.info.sender_count],
])
const canHistory = computed(() => hasPerm(PERM.operations.content.timeline.read))
const history = ref({})
let task = 0, page = 0, snapshot = ''

/** """仅加载当前打开的栏目，切换消息或分页时丢弃过期响应。""" */
async function fetchRows(append = false) {
  const id = ++task
  const tab = props.tab
  if (!append) {
    messageApi.closeSnapshot(snapshot)
    snapshot = ''
    history.value = {}
    items.value = []
    chain.value = []
    incomplete.value = more.value = thread.value = truncated.value = false
    discussion.value = []
    roster.value = {}
    page = 0
  }
  busy.value = failed.value = false
  if (['info','analysis'].includes(tab) || (['replies','history'].includes(tab) && !props.selected) ||
      (tab === 'history' && !canHistory.value)) return
  busy.value = true
  try {
    const cid = props.info.conversation_id
    const next = page + 1
    const { data } = await (tab === 'replies' ? messageApi.replies(props.selected.uuid, next)
      : tab === 'history' ? messageApi.history(props.selected.uuid, next)
      : tab === 'members' ? messageApi.members(cid, { page: next, role: role.value, keyword: keyword.value, scope: scope.value, period: period.value })
      : messageApi.stream(cid, { media:true, message_type:kind.value, before:items.value.at(-1)?.uuid, snapshot:snapshot || 'start' }))
    if (task !== id) return messageApi.closeSnapshot(data.snapshot)
    if (tab === 'media') snapshot = data.snapshot
    if (tab === 'history') history.value = { enabled:data.enabled, retention_days:data.retention_days }
    page = next
    if (tab === 'members') {
      roster.value = data
    } else if (tab === 'replies') {
      chain.value = data.chain
      incomplete.value = data.incomplete
      discussion.value = data.discussion || []
      truncated.value = data.truncated
      interruption.value = ({ cycle: '检测到循环引用，已停止回溯', limit: '已达到 16 层回溯上限', unknown: '尚未核实讨论根' })[data.reason] || '更早的引用未采集或不可见'
    }
    more.value = tab === 'media' ? data.has_older : data.more
    items.value.push(...(tab === 'media' ? data.items.slice().reverse() : data.items || data.replies))
  } catch (error) {
    if (id !== task) return
    if (typeof error.code === 'number' || [401, 403, 404].includes(error.response?.status)) {
      items.value = chain.value = discussion.value = []
      roster.value = history.value = {}
      more.value = false
    }
    failed.value = true
  }
  finally { if (id === task) busy.value = false }
}

watch([() => props.tab, () => ['replies','history'].includes(props.tab) ? props.selected?.uuid : null], () => fetchRows(false), { immediate:true })
onBeforeUnmount(() => { ++task; messageApi.closeSnapshot(snapshot) })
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
.media-record { display:flex; align-items:center; gap:8px; min-width:0 }
.media-record .record { min-width:0; flex:1 }
.media-record span { flex-wrap:wrap }
.media-thumb { width:60px; height:60px; flex:none; border-radius:9px; overflow:hidden }
.mobile .media-thumb { width:74px; height:74px }
.media-thumb :deep(.file-thumb) { width:100%; height:100% }
.record:hover,.target:hover,.current { background:#f0f6ff }
.record strong,.pin { display:-webkit-box; -webkit-line-clamp:3; -webkit-box-orient:vertical; overflow:hidden; font-weight:500; color:#334155 }
.record svg { flex:none; font-size:18px }
.thread { padding-left:10px; border-left:2px solid #cbe3ff; margin-bottom:16px }
.metric { margin:12px 0 }
.metric>div { justify-content:space-between }
.metric :deep(.el-progress-bar) { width:100%; flex:auto }
.switcher { display:flex; gap:4px; padding:4px; margin:12px 0; border-radius:10px; background:#edf2fa }
.switcher button { justify-content:center; flex:1; min-height:32px; color:#4b607b; border-radius:7px; font-size:13px }
.switcher button[aria-pressed=true] { color:#175ddc; background:white; box-shadow:0 1px 3px #37558420 }
.history-hint { font-size:13px; line-height:1.65; margin-top:12px; color:#526982 }
.version { overflow-wrap:anywhere; border-left:2px solid #d4e5fd; padding-left:12px }
.version small { display:block; color:#64748b; font-size:12px; margin-top:5px }
.version p { white-space:pre-wrap }
.mobile .version { margin:12px 0; padding:12px 14px; border-radius:10px; background:#f4f8fe; border:0 }
.counts { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:1px; background:#e7eef8; border:1px solid #e7eef8; border-radius:10px; overflow:hidden }
.counts div { background:white; padding:9px 12px }
.counts dt { color:#64748b; font-size:12px }
.counts dd { font-weight:650; font-size:17px; font-variant-numeric:tabular-nums }
.scan { display:grid; margin:12px 0; line-height:1.6; font-size:13px }
.scan span { color:#8c5c17 }
.people-filter { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:7px; margin-bottom:8px }
.people-filter .el-input { grid-column:1/-1 }
.people-filter :deep(.el-input-group__append) { padding:0 }
.people-filter button { min-width:42px; min-height:32px; justify-content:center; font-size:18px }
.person { display:grid; width:100%; grid-template-columns:34px minmax(0,1fr) auto 14px; gap:8px; padding:12px 0; border-bottom:1px solid #e7eef6; text-align:left }
.person:hover { background:#f6faff }
.person strong,.person small { display:block; overflow:hidden; white-space:nowrap; text-overflow:ellipsis }
.person strong { color:#223047; font-size:14px }
.badge { display:grid; place-items:center; border-radius:50%; background:#e4efff; width:34px; height:34px; font-weight:600 }
.jump-root,.pinned { margin:10px 0 }
.pinned button + button { margin:5px 0 0 auto }
.mobile .people-filter { --el-component-size:44px }
.mobile .person { padding:14px 0 }
.mobile .person strong { font-size:16px }
@media (min-width:370px) and (max-width:1023px) { .mobile .counts { grid-template-columns:repeat(4,minmax(0,1fr)) } .mobile .counts div { padding:8px } }
.mobile { padding:0 0 12px; max-height:70dvh; font-size:15px }
.mobile h2 { display:none }
.mobile button { min-height:44px; font-size:14px }
.mobile-facts { display:grid; grid-template-columns:auto 1fr; gap:9px 20px; font-size:14px }
.mobile-facts dd { text-align:right; color:#475569 }
</style>
