<template>
  <div class="message-view" :class="{ compact: !isLgUp }">
    <Header v-if="isLgUp" />
    <div v-if="!info" class="load-state">
      <el-skeleton v-if="loading" :rows="8" animated />
      <el-empty v-else :description="error || '该会话暂不可用'">
        <el-button @click="back">返回</el-button><el-button type="primary" @click="load">重试</el-button>
      </el-empty>
    </div>
    <template v-else-if="isLgUp">
      <DetailPageHeader class="conversation-head" :title="info.conversation_name" :back-handler="back">
        <template #logo><div class="group-avatar"><Icon :icon="info.conversation_type === 'channel' ? 'mdi:bullhorn' : 'mdi:account-group'"/></div></template>
        <template #title>
          <h1>{{ info.conversation_name }} <Icon v-if="info.verified" icon="mdi:check-decagram" class="verified"/></h1>
        </template>
        <template #tags>
          <el-tag><Icon icon="mdi:telegram" class="inline"/> Telegram</el-tag>
          <el-tag type="success">{{ chatType }}</el-tag>
          <el-tag type="info">{{ info.visibility === 'public' ? '公开' : '非公开' }}</el-tag>
          <AddToEvidenceButton :entity="evidence" />
          <a v-if="info.url" :href="info.url" rel="noopener noreferrer" target="_blank"><Icon icon="mdi:open-in-new"/>查看原始链接</a>
        </template>
      </DetailPageHeader>
      <dl class="summary">
        <div v-for="[label, value] in facts" :key="label"><dt>{{ label }}</dt><dd>{{ value }}</dd></div>
      </dl>
      <div class="desk">
        <ArticleDetailWorkbench constrain-height pane-storage-key="message-detail-panes"
          :pane-defaults="{horizontal:[22,51,27],centerVertical:[62,38]}">
          <template #left><MessageNotes v-bind="noteProps" @locate="jump" @change="loadNotes" @add="beginNote()" /></template>
          <template #center>
            <MessageStream ref="stream" :info="info" :notes="notes" :anchor="anchor" @note="beginNote" @panel="openPanel" @selected="selected = $event" />
          </template>
          <template #right>
            <div class="inspector">
              <MessagePanels :info="info" :facts="facts" :selected="selected" :tab="tab" @locate="jump"
                @panel="openPanel" @sender="bySender" @highlight="toggleTarget" />
              <DetailRightActivityRail class="rail" :items="tabs" :model-value="tab" @update:model-value="openPanel" />
            </div>
          </template>
        </ArticleDetailWorkbench>
      </div>
    </template>
    <template v-else>
      <header class="mobile-head">
        <button aria-label="返回检索" @click="back"><el-icon><Back /></el-icon></button>
        <button class="mobile-title" @click="openPanel('info')">
          <strong>{{ info.conversation_name }}</strong>
          <small>Telegram · {{ chatType }} · {{ formatCount(info.message_count) }} 条记录</small>
        </button>
        <button v-if="hasPerm(PERM.operations.search.entity.execute)" aria-label="会话内检索" @click="stream?.showFilters()"><Icon icon="mdi:magnify" /></button>
        <button aria-label="会话资料" @click="openPanel('info')"><Icon icon="mdi:information-outline" /></button>
      </header>
      <MessageStream ref="stream" mobile :info="info" :notes="notes" :anchor="anchor" @note="beginNote" @panel="openPanel" @selected="selected = $event" />
      <nav class="mobile-bar" aria-label="会话工具">
        <button v-for="item in mobileTabs" :key="item.key" :aria-pressed="sheet && tab === item.key" @click="openPanel(item.key)">
          <Icon :icon="item.icon"/>{{ item.label }}
        </button>
      </nav>
      <MobileSheet v-model="sheet" destroy-on-close :title="mobileTabs.find(item => item.key === tab)?.label || '会话资料'">
        <MessageNotes v-if="tab === 'notes'" v-bind="noteProps" @locate="jump" @change="loadNotes" @add="beginNote()" />
        <MessagePanels v-else mobile :info="info" :facts="facts" :selected="selected" :tab="tab"
          @locate="jump" @panel="openPanel" @sender="bySender" @highlight="toggleTarget" />
      </MobileSheet>
    </template>
    <el-dialog v-model="editing" title="添加标注" :width="isLgUp ? '430px' : '92%'" append-to-body>
      <template v-if="draft">
        <p class="note-target">{{ draft.sender }} · {{ messageDate(draft.date) }}</p>
        <blockquote>{{ draft.text }}</blockquote>
        <el-input v-model="draft.note" type="textarea" :rows="4" maxlength="2000" placeholder="填写标注内容" />
        <el-radio-group v-model="draft.color" class="mt-3"><el-radio-button value="yellow">黄色高亮</el-radio-button><el-radio-button value="green">绿色高亮</el-radio-button></el-radio-group>
      </template>
      <template #footer><el-button @click="editing=false">取消</el-button><el-button type="primary" :loading="saving" @click="saveNote">保存标注</el-button></template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Icon } from '@iconify/vue'
import { ElMessage } from 'element-plus'
import Header from '@/components/Header.vue'
import DetailPageHeader from '@/components/page-header/DetailPageHeader.vue'
import ArticleDetailWorkbench from '@/components/detail/ArticleDetailWorkbench.vue'
import DetailRightActivityRail from '@/components/detail/DetailRightActivityRail.vue'
import MobileSheet from '@/components/mobile/MobileSheet.vue'
import AddToEvidenceButton from '@/components/evidence/AddToEvidenceButton.vue'
import MessageStream from '@/components/message/MessageStream.vue'
import MessagePanels from '@/components/message/MessagePanels.vue'
import MessageNotes from '@/components/message/MessageNotes.vue'
import { useMinLg } from '@/composables/useMinLg'
import { messageApi } from '@/api/message'
import { annotationApi } from '@/api/annotation'
import { highlightApi } from '@/api/highlight'
import { PERM } from '@/utils/permissions'
import { hasPerm } from '@/utils/permissionKit'
import { messageDate, messageKindLabel } from '@/utils/message'

const route = useRoute(), router = useRouter()
const { isLgUp } = useMinLg()
const info = ref(null), loading = ref(true), error = ref('')
const selected = ref(null), stream = ref(null), notes = ref([]), noteError = ref(false)
const tab = ref('info'), sheet = ref(false)
const draft = ref(null), editing = ref(false), saving = ref(false)
const annotation = PERM.operations.target.annotation
const anchor = computed(() => typeof route.query.anchor === 'string' ? route.query.anchor : '')
const noteProps = computed(() => ({ notes: notes.value, active: selected.value?.uuid, error: noteError.value }))
const chatType = computed(() => ({ channel: '频道', group: '普通群', supergroup: '超级群组' })[info.value?.conversation_type] || '会话')
const evidence = computed(() => ({ entity_type: 'message', uuid: info.value.uuid, title: info.value.conversation_name, platform: 'Telegram' }))
const formatCount = value => value == null ? '—' : value.toLocaleString('zh-CN')
const facts = computed(() => {
  const group = info.value
  return [
    ['会话 ID', group.conversation_id],
    [group.conversation_type === 'channel' ? '订阅人数' : '群组成员', formatCount(group.member_count)],
    ['已采集消息', formatCount(group.message_count)], [group.conversation_type === 'channel' ? '最新消息' : '发言人数', group.conversation_type === 'channel' ? messageDate(group.last_at, 'day') : formatCount(group.sender_count)],
    ['最早消息', messageDate(group.first_at, 'day')], ['最近采集', messageDate(group.crawled_at)],
  ]
})
const tabs = computed(() => [
  { key: 'info', label: '信息', icon: 'mdi:information-outline' },
  { key: 'analysis', label: '分析', icon: 'mdi:brain' },
  ...(info.value.can_media ? [{ key: 'media', label: '媒体', icon: 'mdi:image-multiple-outline' }] : []),
  ...(info.value.can_members ? [{ key: 'members', label: '成员', icon: 'mdi:account-multiple-outline' }] : []),
  { key: 'replies', label: '回复链', icon: 'mdi:file-tree-outline' },
])
const mobileTabs = computed(() => [{ key: 'notes', label: '标注', icon: 'mdi:note-edit-outline' }, ...tabs.value.filter(t => t.key !== 'info')])
let generation = 0, noteVersion = 0

/** """返回原检索页，直接打开详情时回到统一检索。""" */
function back() {
  if (sheet.value) sheet.value = false
  else if (window.history.state?.back) router.back()
  else router.replace('/search')
}

/** """处理直接会话链接和从证据库进入的 UUID 链接。""" */
async function load() {
  if (!['message-detail', 'message-reference'].includes(route.name)) return
  const id = ++generation
  info.value = selected.value = null
  tab.value = 'info'
  notes.value = []
  sheet.value = editing.value = false
  loading.value = true
  error.value = ''
  try {
    if (!hasPerm(PERM.operations.content.message.read)) throw new Error('无消息读取权限')
    if (route.params.uuid) {
      const { data } = await messageApi.detail(route.params.uuid)
      if (id === generation) await router.replace({ name: 'message-detail',
        params: { platformKey: 'telegram', conversationId: data.conversation_id },
        query: data.record_type === 'message' ? { anchor: data.uuid } : {} })
      return
    }
    if (route.params.platformKey !== 'telegram' || !/^-[1-9]\d{0,18}$/.test(route.params.conversationId)) throw new Error('无效的会话地址')
    const { data } = await messageApi.info(route.params.conversationId)
    if (id !== generation) return
    info.value = data
    loadNotes()
  } catch (e) {
    if (id === generation) error.value = e.message || '无法打开会话'
  } finally {
    if (id === generation) loading.value = false
  }
}

watch([() => route.params.uuid, () => route.params.conversationId, () => route.params.platformKey], load, { immediate: true })
watch(isLgUp, () => { sheet.value = false })

/** """仅取本会话的有效标注，原始偏移用于定位校验。""" */
async function loadNotes() {
  if (!hasPerm(annotation.read) || !info.value) return
  const key = info.value.uuid, version = ++noteVersion
  noteError.value = false
  try {
    const { data } = await annotationApi.list(key, 'message')
    if (info.value?.uuid !== key || version !== noteVersion) return
    notes.value = data.map(n => ({ ...n, createdAt: n.created_at, target: { textOffset: n.target.text_offset } }))
  } catch {
    if (info.value?.uuid === key) noteError.value = true
  }
}

/** """支持选区、整条消息以及仅含附件的消息标注。""" */
function beginNote(row = selected.value, selection = null) {
  if (!row) return ElMessage.info('请先选中一条消息')
  const text = selection?.text || row.clean_content || row.media_resources?.[0]?.file_name || messageKindLabel(row.message_type)
  draft.value = { uuid: row.uuid, text, start: selection?.start ?? 0, sender: row.sender_name || '未知发送者',
    date: row.publish_at, attachment: !row.clean_content || !!selection?.attachment, note: '', color: 'yellow' }
  sheet.value = false
  editing.value = true
}

/** """标注归属会话，消息 UUID 和选区随批注一起保存。""" */
async function saveNote() {
  if (saving.value || !draft.value) return
  const d = draft.value
  saving.value = true
  try {
    await annotationApi.create({ entity_type: 'message', entity_uuid: info.value.uuid, content: d.note.trim(),
      target: { region: 'clean', text_offset: { start: d.start, end: d.start + d.text.length, text: d.text } },
      meta: { message_uuid: d.uuid, sender: d.sender, date: d.date, color: d.color, attachment: d.attachment } })
    editing.value = false
    await loadNotes()
    ElMessage.success('标注已保存')
  } catch { /* 请求层已显示失败原因 */ }
  finally { saving.value = false }
}

/** """窄屏使用底部面板，桌面保留侧栏位置。""" */
function openPanel(key, row) {
  if (row) selected.value = row
  tab.value = key
  sheet.value = !isLgUp.value
}

/** """从标注、回复或媒体回到对应的上下文。""" */
function jump(uuid) {
  sheet.value = false
  stream.value?.locate(uuid)
}

/** """从成员面板进入群内发言检索。""" */
function bySender(id) {
  sheet.value = false
  stream.value?.showFilters(id)
}

/** """复用重点目标操作，更新会话标记。""" */
async function toggleTarget() {
  const group = info.value
  try {
    await highlightApi.setHighlight('message', group.uuid, { is_highlighted: !group.highlight, highlight_reason: '会话详情' })
    group.highlight = !group.highlight
    ElMessage.success(group.highlight ? '已设为重点目标' : '已取消重点目标')
  } catch { /* 请求层统一提示 */ }
}
</script>

<style scoped>
.message-view { min-height:100dvh; background:#f6f8fc; color:#172238 }
.load-state { max-width:950px; margin:auto; padding:80px 24px }
.conversation-head { padding:26px 0; }
.conversation-head :deep(.relative.z-10) { display:flex; align-items:center; justify-content:center }
.conversation-head :deep(.relative.z-10 > .el-button) { position:absolute; left:28px; top:8px }
.conversation-head :deep(.flex.items-start) { max-width:80%; align-items:center }
.group-avatar { display:grid; place-items:center; height:100%; width:100%; font-size:42px; color:white; background:linear-gradient(140deg,#5ab7f5,#2463bf) }
h1 { font-size:clamp(26px,2.35vw,38px); font-weight:750; line-height:1.2; overflow-wrap:anywhere; margin-bottom:10px }
.verified { display:inline; color:#2586df; font-size:.7em }
a, .conversation-head :deep(.el-link) { display:inline-flex; align-items:center; gap:5px; color:#2563dd; font-size:14px }
.summary { display:grid; grid-template-columns:1.15fr repeat(4,1fr) 1.3fr; align-items:center; padding:15px 0; background:white; margin:0 24px; border:1px solid #e1e7ef; border-radius:12px; text-align:center }
.summary div+div { border-left:1px solid #e2e8f0 }
dt { color:#66758d; font-size:13px }
dd { font-size:clamp(13px,1.12vw,17px); font-weight:600; margin-top:4px; font-variant-numeric:tabular-nums; overflow-wrap:anywhere }
.message-view:not(.compact) { height:100dvh; display:flex; flex-direction:column }
.message-view:not(.compact) > :not(.desk) { flex:none }
.desk { flex:1; min-height:470px; padding:14px 16px 18px }
.inspector { background:white; border:1px solid #e0e6ef; border-radius:12px; display:flex; width:100%; overflow:hidden }
.rail { width:62px }
.rail :deep(button) { display:flex; flex-direction:column; font-size:12px; gap:3px; height:60px; width:100% }
.rail :deep(.detail-activity-label) { display:block }
.note-target { font-size:13px; color:#64748b }
blockquote { margin:14px 0; padding:10px 14px; border-left:3px solid #60a5fa; background:#f1f5f9; max-height:128px; overflow:auto; overflow-wrap:anywhere }
.compact { position:fixed; inset:0; z-index:34; display:flex; flex-direction:column; min-height:0; height:var(--mobile-viewport-height,100dvh); top:var(--mobile-viewport-top,0); }
.mobile-head,.mobile-bar { background:white; display:flex; align-items:center; flex:none; padding:6px 8px; border-bottom:1px solid #e2e8f0 }
.mobile-head { padding-top:max(6px,env(safe-area-inset-top)) }
.mobile-bar { padding-bottom:max(6px,env(safe-area-inset-bottom)); border-top:1px solid #e2e8f0 }
button { cursor:pointer }
.mobile-head button,.mobile-bar button { display:flex; align-items:center; justify-content:center; min-width:44px; min-height:46px; font-size:22px }
.mobile-head .mobile-title { flex-direction:column; align-items:start; flex:1; min-width:0; padding:0 4px; font-size:17px }
.mobile-title strong,.mobile-title small { overflow:hidden; max-width:100%; white-space:nowrap; text-overflow:ellipsis }
.mobile-title small { font-size:12px; color:#64748b }
.mobile-bar button { flex:1; flex-direction:column; font-size:12px; color:#475569; gap:2px }
.mobile-bar button svg { font-size:21px }
.mobile-bar button[aria-pressed=true] { color:#2563eb }
</style>
