<template>
  <el-button v-if="privateScope || compact" plain :disabled="busy" @click="openPanel">
    {{ privateScope ? '账号专属凭据' : '平台应用凭据' }}
  </el-button>
  <section v-else class="credential-entry" :class="{ compact: mobile }" aria-label="平台应用凭据">
    <Icon icon="mdi:key-outline" width="23" aria-hidden="true" />
    <div>
      <strong>应用凭据</strong>
      <span>{{ statusLabel }}</span>
      <p>{{ entryHint }}</p>
    </div>
    <el-button type="primary" plain :disabled="busy" @click="openPanel">{{ info?.field_names.length ? '管理凭据' : '配置凭据' }}</el-button>
  </section>

  <component :is="mobile ? MobileSheet : ElDialog" :model-value="opened" :title="title"
    v-bind="mobile ? { destroyOnClose: true } : { width: '650px', appendToBody: true, destroyOnClose: true, closeOnClickModal: false }"
    @update:model-value="value => { if (!value) closePanel() }">
    <div class="credentials" :class="{ handheld: mobile }">
      <p v-if="error" role="alert" class="warn">{{ error }}</p>
      <p v-if="busy && !info" role="status">正在检查凭据…</p>
      <template v-if="info">
        <div class="summary">
          <strong>{{ statusLabel }}</strong>
          <small v-if="info.revision">版本 {{ info.revision }} · {{ formatDateTime(info.updated_at) }} 更新</small>
        </div>
        <p>{{ privateScope ? '本账号授权的采集器可读取原值。手动保存 Session 不会自动登录。' : '平台授权的采集器可跨账号使用这些字段。个人 Cookie 和 Session 请在采集账号详情中添加。' }}</p>
        <p v-if="info.collector_site === 'twitter'">
          {{ privateScope ? 'X 关键词搜索需要 cookie（含 auth_token 和 ct0），也可分两项填写。有独立授权头时一并填写 authorization，否则使用平台共享值。' : 'X 关键词搜索可共享 authorization，填写含 Bearer 前缀的完整授权头。个人 Cookie 请保存在账号专属凭据中。' }}
        </p>
        <p v-else-if="info.collector_site">站点 {{ info.collector_site }} 的采集器可用 SDK 获取凭据，字段名由采集器约定。</p>
        <p v-else-if="!info.adapter_registered">平台尚未关联采集站点，目前可保存凭据。</p>
        <p v-else-if="info.required_fields.length">适配器所需字段：{{ info.required_fields.join('、') }}</p>
        <p v-if="!info.key_ready" class="warn">后端会话密钥尚未就绪，请先配置 ACCOUNT_SESSION_KEYS。</p>
        <p v-else-if="info.status === 'unreadable'" class="warn">无法解密。请核对历史密钥，避免清空仍需恢复的凭据。</p>
        <p v-if="insecure && editing" class="warn">当前页面或 API 使用 HTTP。请通过受保护的连接录入真实凭据。</p>

        <template v-if="step === 'overview'">
          <div v-if="info.field_names.length" class="tags">
            <code v-for="key in info.field_names" :key="key">{{ key }}</code>
          </div>
          <p v-if="info.field_names.length">有效期至 {{ info.expires_at ? formatDateTime(info.expires_at) : '未设期限' }} · 字段值不可回显</p>
          <div v-if="info.status !== 'empty'" class="controls">
            <el-button v-if="info.enabled" plain :disabled="busy" @click="confirmAction('disable')">停用凭据</el-button>
            <el-button v-else plain :disabled="busy || !canEdit || expired" @click="confirmAction('enable')">启用凭据</el-button>
            <el-button type="danger" text :disabled="busy" @click="confirmAction('clear')">清空凭据</el-button>
          </div>
        </template>

        <template v-else-if="editing">
          <strong>添加字段</strong>
          <div class="presets">
            <template v-if="info.collector_site === 'twitter'">
              <button type="button" @click="addFields(['authorization'])">Authorization</button>
              <button v-if="privateScope" type="button" @click="addFields(['auth_token', 'ct0'])">X 分项 Cookie</button>
            </template>
            <button v-for="preset in credentialTemplates" :key="preset.label" type="button" @click="addFields(preset.keys)">{{ preset.label }}</button>
          </div>
          <div class="file-line">
            <input ref="picker" type="file" accept=".json,application/json" hidden @change="importFile" />
            <el-button link type="primary" @click="picker?.click()">导入 JSON 文件</el-button>
            <small>单层键值对象 · 最多 128 KiB · 仅在本机解析</small>
          </div>
          <small>字段名公开可见。密钥只填在值中，原字段留空即保留。导入同名字段将在确认后替换。</small>
          <fieldset :disabled="busy" class="fields">
            <article v-for="(row, index) in rows" :key="row.id" :class="{ removed: row.remove }">
              <div class="field-head">
                <code v-if="row.saved">{{ row.name }}</code>
                <el-input v-else v-model="row.name" maxlength="64" autocomplete="off" placeholder="字段名" :aria-label="'字段名 ' + (index + 1)" />
                <button type="button" class="remove" @click="removeRow(index)">{{ row.remove ? '撤销移除' : '移除' }}</button>
              </div>
              <small v-if="row.remove">保存后移除此字段</small>
              <el-input v-else-if="!row.value.includes('\n')" v-model="row.value" type="password" show-password
                autocomplete="new-password" :aria-label="(row.name || '新字段') + ' 的值'" maxlength="65536"
                :placeholder="row.saved ? '已加密，留空保留' : '输入新的值'" @paste="pasteValue($event, row)" />
              <div v-else class="multiline">
                <small>已录入多行文本</small>
                <el-button link @click="row.value = ''">重新填写</el-button>
              </div>
            </article>
          </fieldset>
          <div class="expiry"><label>过期时间（本地）<input v-model="expiry" type="datetime-local" /></label>
            <el-button v-if="expiry" link @click="expiry = ''">取消期限</el-button>
          </div>
        </template>

        <template v-else>
          <strong>{{ descriptions[action] }}</strong>
          <template v-if="action === 'save'">
            <p v-if="pending.fields.length">写入或替换 {{ pending.fields.map(field => field.name).join('、') }}</p>
            <p v-if="pending.remove.length" class="warn">移除 {{ pending.remove.join('、') }}</p>
            <p>到期时间 {{ expiry ? formatDateTime(expiry) : '未设期限' }}</p>
            <p v-if="info.status === 'disabled'">凭据保存后仍然停用。</p>
          </template>
          <p>变更后旧任务无法再次获取该组凭据。已交付给采集器的原值不会自动撤回。</p>
          <p v-if="action === 'clear'" class="warn">清空后无法恢复原值。清空本地记录不会撤销平台签发的凭据。</p>
        </template>
      </template>
    </div>
    <template #footer>
      <div class="credential-footer" :class="{ handheld: mobile }">
        <el-button :disabled="busy" @click="back">{{ step === 'overview' ? '关闭' : '返回' }}</el-button>
        <el-button v-if="!info || stale" :disabled="busy" @click="openPanel">重新加载</el-button>
        <el-button v-else-if="step === 'overview'" type="primary" :disabled="busy || !canEdit" @click="edit">编辑字段</el-button>
        <el-button v-else-if="editing" type="primary" :disabled="busy" @click="review">核对变更</el-button>
        <el-button v-else :type="action === 'clear' ? 'danger' : 'primary'" :loading="busy" @click="submit">确认{{ verbs[action] }}</el-button>
      </div>
    </template>
  </component>
</template>

<script setup>
import { computed, onBeforeUnmount, onDeactivated, onMounted, ref } from 'vue'
import { ElDialog, ElMessage } from 'element-plus'
import { Icon } from '@iconify/vue'
import MobileSheet from '@/components/mobile/MobileSheet.vue'
import { platformApi } from '@/api/platform'
import { formatDateTime } from '@/utils/action'
import { credentialPayload, credentialTemplates, localExpiry, parseCredentialFile } from '@/utils/credentialSet'

const props = defineProps({
  resourceId: { type: String, required: true },
  name: { type: String, required: true },
  scope: { type: String, default: 'platform' },
  mobile: Boolean,
  compact: Boolean,
})
const emit = defineEmits(['changed'])
const privateScope = props.scope === 'account'
const title = computed(() => props.name + (privateScope ? ' · 账号专属凭据' : ' · 应用凭据'))
const opened = ref(false), busy = ref(false), info = ref(null), error = ref(''), stale = ref(false)
const rows = ref([]), expiry = ref(''), picker = ref(null), pending = ref(null)
const step = ref('overview'), action = ref('')
const editing = computed(() => step.value === 'edit')
const labels = { empty: '未配置', configured: '已加密保存', disabled: '已停用', expired: '已过期', unreadable: '解密失败' }
const verbs = { save: '保存', enable: '启用', disable: '停用', clear: '清空' }
const descriptions = { save: '核对本次变更', enable: '确定重新启用凭据？', disable: '确定停用凭据？', clear: '确定永久清空本组凭据？' }
const canEdit = computed(() => info.value?.key_ready && info.value.status !== 'unreadable')
const expired = computed(() => info.value?.expires_at && Date.parse(info.value.expires_at) <= Date.now())
const statusLabel = computed(() => labels[info.value?.status] || (busy.value ? '正在检查' : '未获取状态'))
const entryHint = computed(() => {
  if (!info.value) return '打开后检查配置'
  if (!info.value.key_ready) return '后端密钥未就绪'
  if (info.value.collector_site === 'twitter') return '支持手动凭据搜索，需另行配置账号 Cookie 并授权'
  if (info.value.collector_site) return '可供授权采集器使用，保存后不显示原值'
  if (!info.value.adapter_registered) return '尚未接入采集站点，可先保存凭据'
  const missing = info.value.required_fields.filter(name => !info.value.field_names.includes(name))
  return missing.length ? '缺少字段 ' + missing.join('、') : '保存后不显示原值'
})
const insecure = !window.isSecureContext || (import.meta.env.VITE_API_BASE_URL || 'http:').startsWith('http:')
let generation = 0, rowId = 0

/** 刷新服务器状态，忽略已经关闭面板的迟到响应。 */
async function loadStatus() {
  const ticket = ++generation
  busy.value = true
  try {
    const result = await platformApi.credentialStatus(props.scope, props.resourceId)
    if (generation === ticket) info.value = result.data
  } catch {
    if (generation === ticket) error.value = '无法加载凭据，请检查权限后重试'
  } finally {
    if (generation === ticket) busy.value = false
  }
}

/** 仅保留已存字段名，清除所有待提交值。 */
function discard() {
  generation++
  rows.value = []
  pending.value = null
  expiry.value = ''
  action.value = error.value = ''
  step.value = 'overview'
  stale.value = false
}

/** 关闭后废弃迟到响应和未保存的凭据。 */
function closePanel() {
  discard()
  opened.value = false
  busy.value = false
}

/** 打开时重新检查权限、版本和密钥状态。 */
function openPanel() {
  discard()
  opened.value = true
  info.value = null
  loadStatus()
}

/** 只从元数据初始化编辑草稿。 */
function edit() {
  step.value = 'edit'
  rows.value = info.value.field_names.map(name => ({ id: ++rowId, name, value: '', saved: true }))
  expiry.value = localExpiry(info.value.expires_at)
  addFields(info.value.required_fields)
}

/** 重复添加模板时不清除已输入的值。 */
function addFields(names) {
  for (const name of names) {
    if (name && rows.value.some(row => row.name === name)) continue
    if (rows.value.length >= 32) {
      error.value = '每组最多 32 个字段'
      return
    }
    rows.value.push({ id: ++rowId, name, value: '', saved: false })
  }
}

/** 新字段直接丢弃，已有字段标记待移除。 */
function removeRow(index) {
  const row = rows.value[index]
  if (row.saved) {
    row.remove = !row.remove
    row.value = ''
  } else rows.value.splice(index, 1)
}

/** 单行密码控件会截断多行内容，另行接收多行粘贴。 */
function pasteValue(event, row) {
  const value = event.clipboardData?.getData('text/plain')
  if (value && /[\r\n]/.test(value)) {
    event.preventDefault()
    row.value = value.replace(/\r\n?/g, '\n')
  }
}

/** 只在当前编辑页合并导入字段，离开时丢弃异步解析结果。 */
async function importFile(event) {
  const file = event.target.files?.[0]
  event.target.value = ''
  if (!file) return
  const ticket = ++generation
  error.value = ''
  if (file.size > 131072) {
    error.value = '文件不能超过 128 KiB'
    return
  }
  try {
    const fields = parseCredentialFile(await file.text())
    if (generation !== ticket || !editing.value) return
    const keys = new Set([...rows.value, ...fields].map(item => item.name))
    if (keys.size > 32) throw new Error('每组最多 32 个字段')
    addFields(fields.map(field => field.name))
    for (const field of fields) {
      const row = rows.value.find(item => item.name === field.name)
      row.value = field.value
      row.remove = false
    }
  } catch (err) {
    if (generation === ticket) error.value = err instanceof TypeError ? '无法读取文件' : err.message
  }
}

/** 所有写操作均需核对。 */
function confirmAction(next) {
  ++generation
  action.value = next
  error.value = ''
  step.value = 'review'
}

/** 只展示变更字段名称。 */
function review() {
  try {
    pending.value = credentialPayload(info.value, rows.value, expiry.value)
    confirmAction('save')
  } catch (err) {
    error.value = err.message
  }
}

/** 返回时仅在核对保存步骤保留草稿。 */
function back() {
  if (step.value === 'overview') closePanel()
  else if (step.value === 'review' && action.value === 'save' && !stale.value) {
    pending.value = null
    error.value = ''
    step.value = 'edit'
  } else discard()
}

/** 提交一次版本化修改，结果不确定时先回读，禁止自动重放。 */
async function submit() {
  if (busy.value || stale.value) return
  const ticket = ++generation
  busy.value = true
  try {
    const change = pending.value || { action: action.value, revision: info.value.revision }
    const result = await platformApi.changeCredentials(props.scope, props.resourceId, change)
    if (generation !== ticket) return
    info.value = result.data
    ElMessage.success('凭据已' + verbs[action.value])
    busy.value = false
    discard()
    emit('changed')
  } catch (err) {
    if (generation !== ticket) return
    const response = err.response?.data
    if (!response || response.code === 240903) {
      stale.value = true
      error.value = '配置可能已变化，请重新加载后核对。重新加载会清除未保存的输入。'
    } else error.value = response.message || '未保存，请返回检查输入'
  } finally {
    if (ticket === generation) busy.value = false
  }
}

onMounted(() => { if (!privateScope && !props.compact) loadStatus() })
onDeactivated(closePanel)
onBeforeUnmount(discard)
</script>

<style scoped>
.credential-entry,.summary,.field-head,.multiline,.file-line,.expiry,.controls,.credential-footer { display:flex; align-items:center; gap:12px; }
.credential-entry { padding:16px 20px; border:1px solid #dbeafe; background:#f8fbff; color:#1d4ed8; border-radius:12px; }
.credential-entry div { flex:1; min-width:0; }
.credential-entry strong,.credentials strong { color:#172554; font-size:15px; }
.credential-entry span { margin-left:12px; font-size:13px; }
.credential-entry p,.credentials p,.credentials small { margin:0; font-size:13px; color:#475569; line-height:1.65; overflow-wrap:anywhere; }
.credential-entry.compact { padding:14px; flex-wrap:wrap; margin-bottom:14px; }
.compact span { display:block; margin:0; }
.credentials { display:grid; gap:12px; text-align:left; min-width:0; }
.credentials .warn { color:#9a3412; background:#fff7ed; padding:10px; border-radius:8px; }
.controls,.tags,.presets { display:flex; flex-wrap:wrap; gap:8px; }
.presets button,.tags code { background:#eff6ff; color:#1e40af; padding:6px 10px; border-radius:6px; font-size:13px; overflow-wrap:anywhere; }
.presets button,.remove { cursor:pointer; }
.remove { color:#b91c1c; flex:none; font-size:13px; }
.fields { display:grid; gap:10px; min-width:0; padding:0; border:0; }
.fields article { display:grid; grid-template-columns:minmax(0, 2fr) minmax(0, 3fr); gap:12px; align-items:center; }
.field-head code,.tags code { overflow-wrap:anywhere; min-width:0; }
.field-head,.summary,.expiry,.multiline { justify-content:space-between; }
.removed code { text-decoration:line-through; color:#64748b; }
.expiry label { display:grid; gap:6px; }
.expiry input { border:1px solid #cbd5e1; border-radius:6px; padding:6px; }
.credential-footer { justify-content:flex-end; }
.credential-footer :deep(.el-button),.controls :deep(.el-button) { margin:0; }
.credentials:not(.handheld) { max-height:62vh; overflow:auto; padding-right:6px; }
.handheld .fields article { display:flex; align-items:stretch; flex-direction:column; gap:6px; border-top:1px solid #e2e8f0; padding-top:10px; }
.handheld .field-head,.handheld .remove,.handheld .presets button,.handheld :deep(.el-input__wrapper) { min-height:44px; }
.handheld .presets { display:grid; grid-template-columns:1fr 1fr; }
.handheld .expiry,.handheld .summary { flex-wrap:wrap; }
.handheld :deep(.el-input__inner),.handheld input { font-size:16px; }
.credential-footer.handheld :deep(.el-button) { flex:1; min-height:44px; }
</style>
