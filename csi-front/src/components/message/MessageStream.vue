<template>
  <section class="stream" :class="{ mobile }">
    <header v-if="!mobile" class="toolbar">
      <h2><Icon icon="mdi:message-text-outline"/>消息记录</h2>
      <form v-if="canSearch" @submit.prevent="search">
        <el-input v-model="draft.keyword" clearable maxlength="300" placeholder="会话内搜索" @clear="clearFilters">
          <template #prefix><el-icon><Search /></el-icon></template>
        </el-input>
        <button type="submit" title="搜索" aria-label="搜索"><el-icon><Search /></el-icon></button>
        <button type="button" title="日期和筛选" aria-label="筛选消息" :aria-pressed="filterVisible" @click="showFilters()"><el-icon><Filter /></el-icon></button>
      </form>
    </header>
    <form v-if="canSearch && filterVisible" class="filters" @submit.prevent="search">
      <el-input v-if="mobile" v-model="draft.keyword" clearable placeholder="搜索消息或文件名" maxlength="300" />
      <el-input v-model="draft.sender" clearable placeholder="发送者或 ID" maxlength="100"/>
      <el-select v-model="draft.message_type" clearable placeholder="消息类型">
        <el-option v-for="kind in Object.keys(info.type_counts)" :key="kind" :value="kind" :label="messageKindLabel(kind)" />
      </el-select>
      <input type="date" aria-label="消息日期" v-model="draft.date" />
      <el-checkbox v-if="info.pins?.length || draft.pinned" v-model="draft.pinned">仅看置顶消息</el-checkbox>
      <div class="filter-actions"><el-button @click="clearFilters">重置</el-button><el-button type="primary" native-type="submit">查询</el-button></div>
    </form>
    <div v-if="filtering || origin" class="context">
      <span>{{ query.topic ? '话题内消息' : filtering ? '筛选结果 · 点击消息查看上下文' : '已定位到消息上下文' }}</span>
      <button v-if="saved && (!filtering || query.topic)" @click="restoreSearch">返回筛选</button>
      <button v-if="query.topic && origin" @click="locate(origin)">返回时间线</button>
      <button v-if="!filtering && origin && selected?.uuid !== origin" @click="locate(origin)">回到命中</button>
      <button @click="clearFilters">查看最新</button>
    </div>
    <div ref="list" class="messages" tabindex="0" aria-label="聊天记录" :aria-busy="busy" @scroll="onScroll" @click.self="selection = null">
      <button v-if="older" class="page" :disabled="busy" @click="more(true)">加载更早消息</button>
      <div v-else-if="rows.length" class="boundary">{{ filtering ? '已到筛选起点' : '已到本地记录起点' }}</div>
      <div v-if="error" class="error" role="alert">{{ error }} <button @click="retry">重试</button> <button @click="clearFilters">查看最新</button></div>
      <el-skeleton v-else-if="!rows.length && busy" :rows="5" animated />
      <el-empty v-else-if="!rows.length" :description="filtering ? '没有匹配的消息' : '暂无已采集消息'" />
      <template v-for="(row, i) in rows" :key="row.uuid">
        <div v-if="!i || messageDate(rows[i-1].publish_at, 'day') !== messageDate(row.publish_at, 'day')" class="date">
          <span>{{ messageDate(row.publish_at, 'day') }}</span>
        </div>
        <article class="line" :data-key="row.uuid" :class="{ active: selected?.uuid===row.uuid,
          album: albums.has(row.uuid), joined: i && albums.get(row.uuid)?.includes(rows[i-1]) }">
          <button class="avatar" :class="row.sender_type" :title="row.sender_name || '未知发送者'"
            @click="canInspect(row) ? emit('person',row.sender_id) : row.sender_id && canSearch ? showFilters(row.sender_id) : choose(row)">
            <el-icon v-if="['channel','group','bot'].includes(row.sender_type)">
              <Promotion v-if="row.sender_type==='channel'" /><Service v-else-if="row.sender_type==='bot'" /><User v-else />
            </el-icon>
            <template v-else>{{ (row.sender_name || '?').slice(0,1) }}</template>
          </button>
          <div class="bubble" tabindex="0" @click="clickRow(row)" @keydown.enter.self="clickRow(row)"
            @contextmenu.prevent="actions(row)" @touchstart.passive="startPress(row)" @touchmove.passive="endPress" @touchend="endPress" @touchcancel="endPress">
            <div class="byline">
              <b>{{ row.sender_name || row.sender_signature || row.sender_username || '未知发送者' }}</b>
              <span v-if="row.sender_type==='channel'">频道</span><span v-if="row.sender_type==='bot'">机器人</span>
              <time :title="messageDate(row.publish_at)">{{ messageDate(row.publish_at, 'time') }}</time>
              <small v-if="row.edit_at">已编辑</small>
              <small v-if="row.forwarded">转发</small><small v-if="row.via_bot">经机器人</small>
              <small v-if="row.safety==='sensitive'" class="sensitive">敏感</small>
              <button aria-label="消息操作" title="消息操作" @click.stop="actions(row)"><el-icon><MoreFilled /></el-icon></button>
            </div>
            <div v-if="albums.get(row.uuid)?.[0]===row && albums.get(row.uuid).length>1" class="album-strip">
              <span><Icon icon="mdi:image-multiple-outline"/>相册 · {{ albums.get(row.uuid).length }} 条</span>
              <button v-for="entry in albums.get(row.uuid)" :key="entry.uuid" :title="'定位消息 #' + entry.message_id"
                :aria-label="'定位相册消息 #' + entry.message_id" @click.stop="locate(entry.uuid)">
                <FileThumb v-if="attachments.get(entry.uuid + ':[0]')?.actions?.includes('thumbnail')"
                  :item="attachments.get(entry.uuid + ':[0]')" />
                <template v-else>#{{ entry.message_id }}</template>
              </button>
            </div>
            <button v-if="row.topic" class="topic" @click.stop="openTopic(row)"><strong>#</strong> {{ row.topic.text || '查看话题' }}</button>
            <button v-if="row.reply_to" class="quote" :disabled="!row.parent" @click.stop="locate(row.parent.uuid,row.uuid)">
              <Icon icon="mdi:reply" />{{ row.parent ? [row.parent.sender_name, row.parent.text || messageKindLabel(row.parent.message_type)].filter(Boolean).join(' · ') : '原消息未采集或不可见' }}
            </button>
            <p v-if="row.clean_content" class="body" @mouseup="capture(row, $event.currentTarget)" @touchend="capture(row, $event.currentTarget)">
              <span v-for="(seg, pos) in segments(row)" :key="pos" :class="[seg.type, { hit:seg.match, marked:seg.mark, green:seg.color==='green' }]"
                :title="seg.type === 'emoji' ? '自定义表情的原文' : undefined">{{ seg.text }}</span>
            </p>
            <button v-if="selection?.uuid===row.uuid" class="inline-action" @click.stop="addSelected(row)"><Icon icon="mdi:marker"/>标注所选文字</button>
            <div v-for="(file, n) in row.media_resources" :key="n" class="file"
              :class="{ noted: hasNote(row,n), picture: ['image','video_note','animation','sticker'].includes(file.type) && info.can_media,
                round: file.type==='video_note', sticker: file.type==='sticker' }">
              <template v-for="item in [attachments.get(row.uuid + ':[' + n + ']')]" :key="item?.reference.id || n">
                <button v-if="item?.file && !item.blocked" type="button" class="media-entry" @touchstart.stop
                  :aria-label="'打开' + messageKindLabel(file.type) + ' #' + row.message_id" @click.stop="viewer.open(item)">
                  <FileThumb v-if="item.actions.includes('thumbnail')" class="thumb" :item="item" />
                  <Icon v-else :icon="item.actions.includes('preview') ? 'mdi:play-circle' : fileIcon(file.type)" />
                  <span><strong>{{ file.file_name || messageKindLabel(file.type) }}</strong>
                    <small>{{ fileSize(item.file.size) }} · {{ item.actions.includes('preview') ? '点击预览' : '查看文件' }}</small>
                  </span>
                </button>
                <template v-else>
                  <Icon :icon="fileIcon(file.type)" />
                  <div><strong>{{ file.file_name || messageKindLabel(file.type) }}</strong>
                    <small>{{ [file.mime_type, fileSize(file.size), fileState(item)].filter(Boolean).join(' · ') }}</small>
                  </div>
                </template>
              </template>
              <button v-if="canMark" aria-label="标注附件" @click.stop="emit('note',row,{attachment:true,slot:n,text:file.file_name || messageKindLabel(file.type)})"><el-icon><EditPen /></el-icon></button>
            </div>
            <small v-if="!row.clean_content && !row.media_resources.length">[{{ messageKindLabel(row.message_type) }}]</small>
            <div v-if="row.reactions?.length || row.view_count != null || row.visible_replies || row.reply_to" class="foot">
              <span v-for="(reaction,j) in row.reactions?.slice(0,3)" :key="j">{{ /^[0-9]+$|^other$/.test(reaction.emoji) ? '表情' : reaction.emoji }} {{ reaction.count }}</span>
              <span v-if="row.view_count != null"><Icon icon="mdi:eye-outline"/> {{ row.view_count.toLocaleString() }}</span>
              <button v-if="row.visible_replies || row.reply_to" @click.stop="emit('panel','replies',row)"><Icon icon="mdi:reply-outline"/>{{ row.visible_replies ? row.visible_replies + ' 条回复' : '查看回复链' }} ›</button>
            </div>
          </div>
          <button v-if="marks(row).length" class="note-icon" title="已标注" @click="choose(row); mobile && emit('panel','notes')"><Icon icon="mdi:note-text-outline"/></button>
        </article>
      </template>
      <button v-if="newer" class="page" :disabled="busy" @click="more(false)">加载更晚消息</button>
    </div>
    <MessageMediaViewer ref="viewer" :items="files" :rows="rows" :mobile="mobile" />
    <footer v-if="!mobile || newer || away">
      <span><Icon icon="mdi:lock-outline"/>只读采集记录</span>
      <button @click="clearFilters"><Icon icon="mdi:arrow-down"/>查看最新</button>
    </footer>
    <component :is="mobile ? MobileSheet : ElDialog" v-model="menu" title="消息操作" :width="mobile ? undefined : '360px'" append-to-body>
      <div v-if="selected" class="action-menu">
        <small>{{ selected.sender_name }} · {{ messageDate(selected.publish_at) }} · #{{ selected.message_id }}</small>
        <button v-if="canMark" @click="menu=false; addSelected(selected)"><Icon icon="mdi:note-plus-outline"/>{{ selection?.uuid===selected.uuid ? '标注所选文字' : '添加标注' }}</button>
        <button @click="menu=false; emit('panel','replies',selected)"><Icon icon="mdi:file-tree-outline"/>查看回复链</button>
        <button v-if="hasPerm(PERM.operations.content.timeline.read)" @click="menu=false; emit('panel','history',selected)"><Icon icon="mdi:history"/>查看修订历史</button>
        <button v-if="hasPerm(PERM.operations.target.highlight.update)" @click="menu=false; emit('highlight',selected)">
          <Icon :icon="selected.highlight?'mdi:star':'mdi:star-outline'"/>{{ selected.highlight ? '取消消息重点' : '标记重点消息' }}
        </button>
        <button v-if="canInspect(selected)" @click="menu=false;emit('person',selected.sender_id)"><Icon icon="mdi:account-outline"/>查看会话内资料</button>
        <button v-if="selected.sender_id && canSearch" @click="menu=false;showFilters(selected.sender_id)"><Icon icon="mdi:account-search-outline"/>查看该发送者的消息</button>
        <button v-if="selected.clean_content" @click="copyText"><Icon icon="mdi:content-copy"/>复制消息</button>
        <a v-if="selected.url" :href="selected.url" target="_blank" rel="noopener noreferrer"><Icon icon="mdi:open-in-new"/>查看原消息</a>
        <button v-if="info.can_manage" class="withdraw" @click="menu=false;emit('decide',selected,'withdraw')"><Icon icon="mdi:message-off-outline"/>撤回本地消息</button>
        <AddToEvidenceButton :entity="{ entity_type:'message', uuid:selected.uuid, content_version:selected.content_version, title:'会话消息', platform:'Telegram' }"/>
      </div>
    </component>
  </section>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { ElDialog, ElMessage } from 'element-plus'
import { Icon } from '@iconify/vue'
import MobileSheet from '@/components/mobile/MobileSheet.vue'
import AddToEvidenceButton from '@/components/evidence/AddToEvidenceButton.vue'
import { useManagedFiles } from '@/composables/useManagedFiles'
import { archiveLabels, fileLabels } from '@/utils/files'
import FileThumb from '@/components/files/FileThumb.vue'
import MessageMediaViewer from './MessageMediaViewer.vue'
import { messageApi } from '@/api/message'
import { messageKindLabel, fileSize, messageDate, dayRange, splitMessage, mergeStream, messageAlbums, wholeSelection } from '@/utils/message'
import { hasPerm } from '@/utils/permissionKit'
import { PERM } from '@/utils/permissions'

const props = defineProps({ info: { type: Object, required: true }, mobile: Boolean, notes: Array, anchor: String })
const emit = defineEmits(['selected', 'panel', 'note', 'person', 'decide', 'highlight', 'position', 'invalidate'])
const list = ref(null), rows = ref([]), selected = ref(null), selection = ref(null)
const viewer = ref(null)
const { items: files, busy: resolving, failed: fileError } = useManagedFiles('message',
  () => props.info.can_media ? rows.value.filter(row => row.media_resources?.length) : [], { preview: false })
const attachments = computed(() => new Map(files.value
  .map(item => [item.reference.owner_id + ':' + item.reference.slot, item])))
const fileState = item => item?.blocked ? fileLabels[item.file?.status] || '不可用'
  : archiveLabels[item?.reference.archive_status] || (resolving.value ? '检查中' : fileError.value ? '暂时无法读取' : '仅元数据')
const busy = ref(false), error = ref(''), older = ref(false), newer = ref(false), away = ref(false)
const menu = ref(false), filterVisible = ref(false), draft = ref({}), query = ref({}), saved = ref(null)
const origin = ref('')
const filtering = computed(() => Object.keys(query.value).length > 0)
const canSearch = computed(() => hasPerm(PERM.operations.search.entity.execute))
const canMark = computed(() => !props.info.profile_pending && hasPerm(PERM.operations.target.annotation.create))
const canInspect = row => props.info.can_members && row.sender_id && ['user', 'bot'].includes(row.sender_type)
const albums = computed(() => messageAlbums(rows.value))
let task = 0, timer, positionTimer, lastPage = null, snapshot = ''
// 缩略图异步到达时，固定首个可见气泡的位置。用户在底部时保留最新消息。
watch(files, async () => {
  const el = list.value
  if (!el || busy.value) return
  const bottom = el.scrollHeight - el.clientHeight - el.scrollTop < 2
  const first = Array.from(el.querySelectorAll('[data-key]')).find(node => node.offsetTop + node.offsetHeight > el.scrollTop)
  if (!first) return
  const y = first.offsetTop
  const scroll = el.scrollTop
  await nextTick()
  if (!el.contains(first) || busy.value || el.scrollTop !== scroll) return
  el.scrollTop = bottom ? el.scrollHeight : scroll + first.offsetTop - y
})
const grouped = computed(() => {
  const byId = new Map()
  for (const note of props.notes || []) {
    const key = note.meta.message_uuid
    if (!byId.has(key)) byId.set(key, [])
    byId.get(key).push(note)
  }
  return byId
})
const marks = row => grouped.value.get(row.uuid) || []
const hasNote = (row, n) => marks(row).some(({ meta }) => meta.attachment && !meta.attachment_stale &&
  meta.attachment_slot === n && meta.media_version === row.media_version)
const segments = row => splitMessage(row.clean_content, marks(row).filter(n => !n.meta.attachment &&
  (!n.meta.content_version || n.meta.content_version === row.content_version)), query.value.keyword, row.spans)
const fileIcon = kind => ({ image: 'mdi:image-outline', video: 'mdi:movie-outline', video_note: 'mdi:video-outline',
  animation: 'mdi:file-gif-box', sticker: 'mdi:sticker-emoji', voice: 'mdi:microphone-outline', audio: 'mdi:music-note' })[kind] || 'mdi:file-document-outline'

/** """保留当前消息供右侧工具、标注及回复使用。""" */
function choose(row) {
  selected.value = row
  emit('selected', row)
}

/** """检索结果定位到未过滤的上下文，划选时保持原位置。""" */
function clickRow(row) {
  if (window.getSelection()?.toString() || menu.value) return
  if (filtering.value) locate(row.uuid)
  else choose(row)
}

/** """切换上下文并定位锚点，旧请求不能覆盖当前会话。""" */
async function reset(anchor = '', offset) {
  const id = ++task
  busy.value = true
  error.value = ''
  lastPage = null
  messageApi.closeSnapshot(snapshot)
  snapshot = ''
  clearTimeout(positionTimer)
  selection.value = null
  rows.value = []
  older.value = newer.value = false
  choose(null)
  try {
    const { data } = await messageApi.stream(props.info.conversation_id, { ...query.value, anchor: anchor || undefined, snapshot:'start' })
    if (task !== id) return messageApi.closeSnapshot(data.snapshot)
    snapshot = data.snapshot
    rows.value = data.items
    older.value = data.has_older
    newer.value = data.has_newer
    const focused = data.items.find(r => r.uuid === data.anchor_uuid) || data.items.at(-1)
    choose(focused || null)
    await nextTick()
    const el = list.value
    if (el && id === task) {
      const node = data.anchor_uuid && el.querySelector('[data-key="' + CSS.escape(data.anchor_uuid) + '"]')
      el.scrollTop = node ? node.offsetTop - (offset ?? Math.max(10, (el.clientHeight - node.clientHeight) / 2)) : el.scrollHeight
    }
  } catch (e) {
    if (task === id) error.value = e.message || '读取消息失败'
  } finally { if (task === id) busy.value = false }
}

/** """使用可见边缘行校准滚动，避免向上加载时跳动。""" */
async function more(previous) {
  if (!rows.value.length || busy.value) return
  const id = ++task
  const el = list.value
  const edge = previous ? rows.value[0] : rows.value.at(-1)
  const node = el.querySelector('[data-key="' + CSS.escape(edge.uuid) + '"]')
  const oldY = node?.getBoundingClientRect().top
  busy.value = true
  error.value = ''
  lastPage = previous
  try {
    const { data } = await messageApi.stream(props.info.conversation_id,
      { ...query.value, [previous ? 'before' : 'after']: edge.uuid, snapshot })
    if (id !== task) return
    const truncated = rows.value.length + data.items.length > 300
    older.value = previous ? data.has_older : older.value || truncated
    newer.value = previous ? newer.value || truncated : data.has_newer
    rows.value = mergeStream(rows.value, data.items, previous)
    await nextTick()
    if (id === task && node?.isConnected) el.scrollTop += node.getBoundingClientRect().top - oldY
  } catch (e) {
    if (task !== id) return
    if (e.response?.data?.data?.reason === 'snapshot_expired') {
      ElMessage.info('阅读快照已失效，正在重新定位')
      await reset(edge.uuid, node ? node.offsetTop - el.scrollTop : undefined)
    } else if (typeof e.code === 'number' || [401, 403, 404].includes(e.response?.status)) {
      rows.value = []
      choose(null)
      emit('invalidate')
    } else error.value = e.message || '翻页失败'
  } finally { if (id === task) busy.value = false }
}

/** """仅在靠近相应边界时请求下一页。""" */
function onScroll() {
  const el = list.value
  const gap = el.scrollHeight - el.clientHeight - el.scrollTop
  away.value = gap > 100
  if (busy.value || error.value) return
  clearTimeout(positionTimer)
  positionTimer = setTimeout(() => {
    if (!list.value || busy.value || filtering.value) return
    const nodes = Array.from(el.querySelectorAll('[data-key]'))
    const inView = nodes.filter(node => node.offsetTop < el.scrollTop + el.clientHeight && node.offsetTop + node.offsetHeight > el.scrollTop)
    const row = inView.find(n => n.dataset.key === selected.value?.uuid) || inView.at(-1)
    if (row) emit('position', row.dataset.key)
  }, 200)
  if (el.scrollTop < 28 && older.value) more(true)
  else if (gap < 28 && newer.value) more(false)
}

/** """保存首次命中，允许沿引用跳转后回看原消息。""" */
function locate(uuid, hit = uuid) {
  if (filtering.value && !query.value.topic) remember(hit)
  if (!origin.value) origin.value = hit
  filterVisible.value = false
  query.value = {}
  reset(uuid)
}

/** """仅保存检索条件和相对偏移，返回时重新核验可见性。""" */
function remember(hit) {
  const node = list.value?.querySelector('[data-key="' + CSS.escape(hit) + '"]')
  saved.value = { query: query.value, hit, offset: node ? node.offsetTop - list.value.scrollTop : undefined }
  origin.value = hit
}

/** """话题按当前会话已核验的根消息定位，退出时回到原消息。""" */
function openTopic(row) {
  if (filtering.value && !query.value.topic) remember(row.uuid)
  if (!origin.value) origin.value = row.uuid
  query.value = { topic: row.topic.uuid }
  filterVisible.value = false
  reset(row.uuid)
}

/** """按发言者直接过滤，或展开可编辑检索条件。""" */
function showFilters(sender) {
  if (sender) {
    draft.value = { sender }
    search()
  } else filterVisible.value = !filterVisible.value
}

/** """转成本地日期窗口，清理空白条件。""" */
function search() {
  const { keyword, sender, message_type, date, pinned } = draft.value
  query.value = Object.fromEntries(Object.entries({ keyword:keyword?.trim(), sender:sender?.trim(),
    message_type, pinned, ...dayRange(date) }).filter(([,v]) => v))
  origin.value = ''
  saved.value = null
  filterVisible.value = false
  reset()
}

/** """恢复筛选条件并回到刚才的检索命中。""" */
function restoreSearch() {
  const { query: previous, hit, offset } = saved.value
  query.value = previous
  saved.value = null
  reset(hit, offset)
}

/** """清空条件并重新读取会话末尾。""" */
function clearFilters() {
  draft.value = {}
  search()
}

const retry = () => lastPage == null ? reset(origin.value) : more(lastPage)

/** """选区限定在单条消息正文内，保存 UTF-16 偏移及原文快照。""" */
function capture(row, el) {
  if (!canMark.value) return
  const sel = window.getSelection()
  selection.value = null
  if (!sel?.rangeCount || sel.isCollapsed || !el.contains(sel.anchorNode) || !el.contains(sel.focusNode)) return
  const range = sel.getRangeAt(0)
  const prefix = range.cloneRange()
  prefix.selectNodeContents(el)
  prefix.setEnd(range.startContainer, range.startOffset)
  const offset = prefix.toString().length
  const exact = range.toString()
  const { start, end } = wholeSelection(row.clean_content, offset, offset + exact.length)
  const text = row.clean_content.slice(start, end)
  if (exact && row.clean_content.slice(offset, offset + exact.length) === exact) {
    selection.value = { uuid: row.uuid, text, start }
    choose(row)
  }
}

/** """传递当前选区或整条消息，关闭悬浮操作。""" */
function addSelected(row) {
  emit('note', row, selection.value?.uuid === row.uuid ? selection.value : null)
  selection.value = null
}

/** """打开当前消息的独立操作菜单。""" */
function actions(row) {
  choose(row)
  menu.value = true
}

const endPress = () => clearTimeout(timer)
/** """长按打开消息操作，移动或松手取消计时。""" */
function startPress(row) {
  endPress()
  if (props.mobile) timer = setTimeout(() => { if (!window.getSelection()?.toString()) actions(row) }, 550)
}

/** """在内网站点的非安全上下文使用浏览器本地复制。""" */
async function copyText() {
  const text = selected.value.clean_content
  try {
    if (navigator.clipboard) await navigator.clipboard.writeText(text)
    else {
      const box = document.createElement('textarea')
      box.value = text
      document.querySelector('.action-menu').append(box)
      box.select()
      const ok = document.execCommand('copy')
      box.remove()
      if (!ok) throw new Error()
    }
    menu.value = false
    ElMessage.success('已复制')
  } catch { ElMessage.info('请选中文字手动复制') }
}

watch(() => props.anchor, value => { if (value) locate(value); else clearFilters() }, { immediate:true })
onBeforeUnmount(() => { ++task; endPress(); clearTimeout(positionTimer); messageApi.closeSnapshot(snapshot) })
defineExpose({ locate, showFilters })
</script>
<style scoped>
.stream { display:flex; flex-direction:column; min-height:0; background:white; border:1px solid #dae3ef; border-radius:12px; overflow:hidden; flex:1; color:#1e293b }
.toolbar, .toolbar form, h2, .byline, .file, .foot, .foot span, footer, footer span, .context, button, .action-menu a, .action-menu button { display:flex; align-items:center; gap:8px }
.toolbar,.context,footer { justify-content:space-between; padding:11px 16px; gap:6px }
.toolbar { border-bottom:1px solid #e2e8f0 }
h2 { font-size:18px; white-space:nowrap; font-weight:700 }
h2 svg { color:#2285ee; font-size:23px }
.toolbar form { max-width:60%; gap:4px }
button,.action-menu a { cursor:pointer; color:#286bd5; font-size:13px; line-height:1.5; text-align:left }
button:disabled { cursor:default }
.toolbar button { color:#475569; font-size:21px; padding:6px }
button:not(.el-button):hover,button[aria-pressed=true] { color:#175acc }
.filters { display:grid; grid-template-columns:1fr 1fr; gap:10px; padding:12px; border-bottom:1px solid #e2e8f0 }
.filters input { min-width:0; font-size:14px; border:1px solid #d5dce5; border-radius:5px; padding:4px 8px }
.filters .filter-actions { grid-column:2; display:flex; justify-content:flex-end }
.filters .el-checkbox { margin:0; align-self:center }
.context { font-size:12px; line-height:1.6; background:#e1efff; color:#305683; padding:6px 12px; flex-wrap:wrap }
.context span { margin-right:auto }
.messages { position:relative; flex:1; min-height:0; background:linear-gradient(145deg,#f1f6fc,#eaf1fa); overflow-y:auto; overflow-anchor:none; overscroll-behavior:auto; padding:9px 18px 10px; scroll-padding:12px }
.page,.boundary,.date { text-align:center; margin:5px auto 11px; font-size:12px; color:#64748b }
.date span,.page { display:block; width:fit-content; background:#ffffffde; padding:3px 13px; margin:auto; border-radius:18px; border:1px solid #e1e9f3 }
.page { color:#286bd5; padding:6px 14px }
.error { padding:12px; text-align:center; color:#9f3420; font-size:14px }
.error button { display:inline; margin-left:8px }
.line { display:flex; align-items:start; gap:11px; margin:0 0 14px; position:relative }
.avatar { width:40px; height:40px; flex:none; border-radius:50%; display:grid; place-items:center; background:#d6e4ff; border:1px solid white; font-weight:650; color:#3752a3; font-size:17px }
.avatar.channel,.avatar.group { color:white; font-size:21px; background:linear-gradient(140deg,#5fc0ef,#2081dc) }
.bubble { position:relative; padding:9px 13px 10px; max-width:calc(100% - 90px); min-width:0; box-shadow:0 1px 3px #34588c16; background:white; border:1px solid #e3e9f1; border-radius:3px 13px 13px 13px; font-size:15px; line-height:1.65; overflow-wrap:anywhere }
.bubble:before { content:''; position:absolute; left:-7px; top:0; border-top:9px solid white; border-left:8px solid transparent }
.active .bubble { background:#f5faff; border-color:#83b6f9; box-shadow:0 0 0 2px #3982ff0c }
.active .bubble:before { border-top-color:#83b6f9 }
.byline { gap:7px; font-size:13px; flex-wrap:wrap; color:#64748b; margin-bottom:2px }
.byline b { color:#2467cc; font-size:14px }
.byline time { font-size:12px }
.byline span { font-size:11px; padding:0 6px; color:#247cc5; background:#e1efff; border-radius:4px }
.byline button { font-size:18px; color:#75869e; padding:1px 4px; margin-left:auto }
.body { white-space:pre-wrap; user-select:text; cursor:text }
.body .emoji { display:inline; font-size:1.28em; line-height:1.2; vertical-align:-.06em }
.body .mention,.body .link { color:#2467cc }
.byline .sensitive { color:#b45309 }
.album.joined { margin-top:-10px }
.album.joined .avatar { visibility:hidden }
.joined .bubble { border-radius:8px 12px 12px 8px }
.joined .bubble:before { display:none }
.album-strip { display:flex; flex-wrap:wrap; align-items:center; gap:4px; max-width:310px; margin:5px 0 9px }
.album-strip span { display:flex; align-items:center; gap:5px; font-size:12px; color:#475569; width:100% }
.album-strip button { display:grid; place-items:center; flex:1 0 40px; max-width:70px; background:#e7f1ff; border-radius:6px; min-height:44px; overflow:hidden; font-size:12px }
.album-strip button :deep(img) { object-fit:cover; height:48px; width:100% }
.marked,.hit { border-radius:3px; background:#ffeb91 }
.marked.green,.file.noted { background:#bcf5d6 }
.quote { border-left:3px solid #5b9af0; background:#e6f0fc; color:#36516e; padding:5px 9px; border-radius:4px; margin:5px 0; width:100%; max-height:66px; overflow:hidden }
.quote svg { flex:none }
.file { border:1px solid #dbe5f0; border-radius:8px; padding:9px; gap:10px; margin-top:8px; background:#f3f7fc; max-width:360px }
.file>svg { flex:none; color:#3783da; font-size:29px }
.file strong { display:block; font-size:14px }
.file small { color:#697b90; font-size:12px; display:block }
.file button { margin-left:auto; font-size:18px; padding:4px }
.file .media-entry { margin:0; text-align:left; min-width:0; flex:1; color:#185eab; overflow-wrap:anywhere; gap:10px }
.media-entry>svg { flex:none; font-size:34px; color:#297dd5 }
.file.picture { width:min(320px,100%); min-height:144px; position:relative }
.picture .media-entry:has(.thumb) { padding:0; display:grid; gap:6px; grid-template-columns:minmax(0,1fr) }
.picture .media-entry:has(.thumb) strong { display:none }
.picture .thumb { width:100%; height:clamp(136px,22vh,232px); border-radius:6px; background:#e6edf6 }
.picture .thumb :deep(img) { object-fit:contain }
.picture.round,.picture.sticker { width:min(214px,100%); min-height:70px }
.picture.round .media-entry .thumb { border-radius:50%; overflow:hidden; width:100%; height:auto; aspect-ratio:1 }
.picture.round .thumb :deep(img) { object-fit:cover }
.picture.sticker .media-entry .thumb { height:144px; background:transparent }
.picture.sticker { border-color:transparent; background:transparent; padding:0 }
.picture .media-entry + button { position:absolute; right:9px; bottom:4px }
.mobile .file button { min-width:40px; min-height:44px; justify-content:center }
.mobile .file .media-entry { justify-content:flex-start }
.mobile .picture .thumb { height: min(49vw,235px) }
.foot { color:#64748b; font-size:12px; margin-top:7px; flex-wrap:wrap }
.foot span { gap:4px }
.foot button { margin-left:auto }
.note-icon { color:#d69302; font-size:21px }
.inline-action { margin-top:5px; padding:4px 10px; background:#dceaff; border-radius:6px }
footer { font-size:12px; color:#64748b; padding:9px 16px; border-top:1px solid #e2e8f0 }
.topic { max-width:100%; display:block; text-overflow:ellipsis; overflow:hidden; white-space:nowrap; padding:5px 0; color:#2364b8 }
.topic strong { font-weight:600 }
.action-menu button.withdraw { color:#b23c38 }
.action-menu { display:grid; gap:3px }
.action-menu button,.action-menu a { min-height:44px; padding:0 8px; font-size:15px; color:#334155 }
.action-menu svg { font-size:20px; color:#377dd6 }
.mobile { border-radius:0; border:0 }
.mobile .messages { padding:8px 10px 10px; overscroll-behavior:contain }
.mobile .bubble { max-width:calc(100% - 56px); font-size:16px; padding:8px 11px }
.mobile .line { gap:8px }
.mobile .avatar { width:34px; height:34px }
.mobile .note-icon { position:absolute; right:-4px; top:8px }
.mobile .byline button { padding:4px 6px }
.mobile .filters :deep(.el-input),.mobile .filters :deep(.el-select) { min-width:0; --el-component-size:40px }
.mobile .filters { grid-template-columns:minmax(0,1fr) minmax(0,1fr); gap:8px }
.mobile .filters .filter-actions .el-button { min-height:40px }
.mobile .filters .filter-actions { flex-wrap:wrap; gap:6px }
.mobile .filters .filter-actions .el-button + .el-button { margin-left:0 }
.mobile .filters input { width:100% }
.mobile .foot button,.mobile .context button,.mobile footer button { min-height:32px }
.mobile footer { padding:3px 13px }
</style>
