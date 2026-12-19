<template>
  <section class="account-operations" :class="{ handheld: mobile }" aria-label="账号运行管理">
    <div v-if="mode === 'overview'">
      <div class="account-title">
        <strong>{{ account.enabled ? '调度已启用' : '调度已停用' }}</strong>
        <el-tag :type="account.login_state === 'ready' ? 'success' : 'info'" effect="plain">
          {{ loginStates[account.login_state] || '未登录' }}
        </el-tag>
        <el-tag v-if="account.is_busy" type="warning">使用中</el-tag>
      </div>
      <div class="run-facts">
        <div><span>最近核验</span><strong>{{ formatDateTime(account.last_checked_at, { defaultValue: '尚未检查' }) }}</strong></div>
        <div><span>最早重试</span><strong>{{ formatDateTime(account.retry_at, { defaultValue: '无需等待' }) }}</strong></div>
        <div><span>请求额度</span><strong>{{ quota }}</strong></div>
        <div><span>受管代理</span><strong>{{ account.environment?.proxy || '未指定' }}</strong></div>
      </div>
      <p v-if="hint" class="account-hint">{{ hint }}</p>
      <div class="account-actions">
        <el-button v-if="canLogin && (!account.has_session || account.login_state === 'reauth_required')" type="primary" :disabled="blocked" @click="enter('start')">{{ account.login_state === 'reauth_required' ? '重新登录' : '登录平台' }}</el-button>
        <el-button v-if="canLogin && account.has_session" type="primary" plain :disabled="blocked" @click="perform('check')">检查登录</el-button>
        <el-button v-if="hasPerm(perm.authorize) && (account.has_grants || account.feedback_site || (account.operations?.length && account.identity_bound))" :disabled="busy" @click="editGrants">目标授权</el-button>
        <el-button v-if="account.can_confirm_recovery && hasPerm(perm.authenticate)" :disabled="busy" type="warning" plain @click="decide('confirm-recovery')">核验恢复</el-button>
        <el-button v-if="hasPerm(perm.state)" :disabled="busy" @click="decide(account.enabled ? 'disable' : 'enable')">{{ account.enabled ? '停用' : '启用' }}</el-button>
        <el-button v-if="hasPerm(perm.state) && stale" type="warning" plain :disabled="busy" @click="decide('release')">回收占用</el-button>
        <el-button v-if="canLogout && account.has_session" type="danger" plain :disabled="busy" @click="decide('logout')">注销会话</el-button>
        <CredentialManager v-if="account.platform_id && hasPerm(PERM.operations.content.platform.credential)"
          :key="account.platform_id" :resource-id="account.platform_id" :name="platformName || account.platform_id" :mobile="mobile" compact />
        <CredentialManager v-if="account.is_holder && hasPerm(perm.credential)" scope="account"
          :resource-id="account.id" :name="account.account_name" :mobile="mobile" @changed="emit('changed')" />
        <el-button v-if="canLogout && account.login_state === 'logout_unconfirmed' && !account.is_busy" type="warning" plain :disabled="busy" @click="decide('confirm-logout')">核验注销</el-button>
      </div>
    </div>

    <template v-else>
      <header class="step-heading">
        <button v-if="mobile" type="button" class="back" :disabled="busy" @click="back">‹ 返回</button>
        <strong>{{ titles[mode] }}</strong>
        <small v-if="mobile">{{ account.account_name }}</small>
      </header>
      <template v-if="mode === 'grants'">
        <p v-if="account.feedback_site" class="step-copy">「使用凭据」允许该站点的采集器读取平台和账号的已启用凭据并直接请求站点。请只给可信采集器授权。仅反馈状态无法读取凭据。</p>
        <p v-else class="step-copy">每条授权只允许一名 CSI 用户执行一项目标操作。删除后保存即撤销。变更后，已创建的行动需要重新发起。</p>
        <div v-if="!grants.length" class="empty-grants">尚未授权任何用户</div>
        <div v-for="(grant, index) in grants" :key="index" class="grant-row">
          <label>执行用户
            <el-select v-if="canListUsers" v-model="grant.user_id" filterable allow-create :loading="subjectLoading"
              placeholder="姓名、用户名或用户 ID" @visible-change="open => open && !subjects.length && loadSubjects()">
              <el-option v-for="user in subjects" :key="user.uuid" :value="user.uuid"
                :label="user.display_name + ' · ' + user.username" />
              <template v-if="moreUsers" #footer>
                <el-button link type="primary" :disabled="subjectLoading" @click="loadSubjects">加载更多用户</el-button>
              </template>
            </el-select>
            <el-input v-else v-model.trim="grant.user_id" maxlength="128" placeholder="CSI 用户 ID" />
          </label>
          <label v-if="account.feedback_site">站点<el-input :model-value="grant.target" disabled /></label>
          <label v-else>目标 ID<el-input v-model.trim="grant.target" maxlength="256" placeholder="平台目标 ID" /></label>
          <label>操作<el-select v-model="grant.operation" placeholder="操作"><el-option v-for="op in account.operations" :key="op" :label="op === 'report_status' ? '仅反馈账号状态' : op === 'use_credentials' ? '使用凭据' : op" :value="op" /></el-select></label>
          <el-button type="danger" link :aria-label="'移除授权 ' + (index + 1)" @click="grants.splice(index, 1)">移除</el-button>
        </div>
        <el-button plain :disabled="busy || grants.length >= 500" @click="addGrant">＋ 添加授权</el-button>
      </template>
      <template v-else-if="mode === 'decision'">
        <p class="step-copy">{{ decisions[decision].message }}</p>
        <p v-if="impact" class="account-hint">{{ impactSummary(impact) }}</p>
      </template>
      <el-form v-else label-position="top" autocomplete="off" @submit.prevent="submit">
        <template v-if="mode === 'start'">
          <p class="step-copy">用当前 CSI 密码复核身份，随后按平台提示完成验证。</p>
          <el-form-item label="平台登录标识"><el-input v-model.trim="identifier" maxlength="256" autocomplete="off" placeholder="填写平台要求的登录标识" /></el-form-item>
          <el-form-item label="当前 CSI 密码"><el-input v-model="password" type="password" autocomplete="current-password" show-password @keyup.enter="submit" /></el-form-item>
        </template>
        <template v-else-if="mode === 'confirm'">
          <p class="step-copy">请核对登录身份，确认后将与此采集账号绑定。</p>
          <strong class="identity">{{ challenge?.identity_hint }}</strong>
        </template>
        <template v-else>
          <p class="step-copy">{{ mode === 'code' ? delivery : '请输入平台的二次验证密码，验证后立即清除。' }}</p>
          <el-form-item :label="mode === 'code' ? '验证码' : '二次验证密码'">
            <el-input v-model="value" :type="mode === 'code' ? 'text' : 'password'" :autocomplete="mode === 'code' ? 'one-time-code' : 'off'" maxlength="1024" @keyup.enter="submit" />
          </el-form-item>
        </template>
        <small v-if="challenge?.expires_at">当前步骤有效至 {{ formatDateTime(challenge.expires_at) }}</small>
        <small v-if="challenge?.resend_at && mode === 'code'">，{{ formatDateTime(challenge.resend_at) }} 后可返回重发</small>
      </el-form>
    </template>
    <p v-if="error" class="account-error" role="alert">{{ error }}</p>
    <div v-if="mode !== 'overview'" class="step-actions">
      <el-button v-if="!mobile" :disabled="busy" @click="back">取消</el-button>
      <el-button :type="mode === 'decision' && ['disable', 'logout'].includes(decision) ? 'danger' : 'primary'" :loading="busy" :disabled="!complete" @click="submit">
        {{ primaryText }}
      </el-button>
    </div>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { actionApi } from '@/api/action'
import CredentialManager from '@/components/platform/CredentialManager.vue'
import { systemApi } from '@/api/system'
import { getAuthState } from '@/stores/auth'
import { formatDateTime } from '@/utils/action'
import { impactSummary, loginStates } from '@/utils/action/collectionAccount'
import { PERM } from '@/utils/permissions'
import { hasPerm } from '@/utils/permissionKit'

const props = defineProps({ account: { type: Object, required: true }, platformName: String, mobile: Boolean })
const emit = defineEmits(['changed', 'editing'])
const perm = PERM.operations.action.account
const mode = ref('overview'), decision = ref(''), busy = ref(false), error = ref(''), impact = ref(null)
const identifier = ref(''), password = ref(''), value = ref(''), challenge = ref(null)
const grants = ref([]), grantVersion = ref(0)
const subjects = ref([]), subjectLoading = ref(false), subjectPage = ref(0), moreUsers = ref(false)
const canListUsers = computed(() => hasPerm(PERM.operations.system.users.listRead))
let active = true

const canLogin = computed(() => props.account.can_authenticate && hasPerm(perm.authenticate))
const canLogout = computed(() => props.account.can_logout && hasPerm(perm.logout))
const blocked = computed(() => busy.value || props.account.is_busy || !props.account.enabled || props.account.login_state === 'logout_unconfirmed')
const stale = computed(() => props.account.is_busy && Date.parse(props.account.scheduler?.lease_expires_at) + 60000 <= Date.now())
const quota = computed(() => {
  const limit = props.account.rate_limit
  if (!limit || limit.strategy === 'none') return '无本地限制'
  return `${limit.current_usage || 0} / ${limit.max_requests} · ${{ minutely: '每分钟', hourly: '每小时', daily: '每天' }[limit.strategy]}`
})
const hint = computed(() => {
  const account = props.account
  if (stale.value) return '占用已超时。请先确认原连接已退出，再回收占用。'
  if (account.login_state === 'logout_unconfirmed') return '本地会话已清除。请在平台核实对应设备已退出，再确认注销。'
  if (account.retry_at) return '账号正在等待平台或本地配额恢复。修改频率不会解除平台限制。'
  if (account.status_reason) return account.status_reason
  if (account.operations?.includes('use_credentials')) return `先保存平台或账号凭据，再在目标授权里选择「使用凭据」。绑定此账号的 ${account.feedback_site} 采集器可通过 SDK 获取原始字段。`
  if (account.feedback_site) return `可授权 ${account.feedback_site} 反馈访问状态，采集器不获取登录凭据。`
  if (account.login_state === 'unsupported' && account.has_session) return '平台暂不可用。注销会清除本地会话，远端设备需要手动核验。'
  if (account.login_state === 'check_required') return '账号运行环境已变更，请先检查登录状态。'
  if (account.login_state === 'unbound') return '登录后，还需要为行动执行人授权具体目标和操作。'
  if (account.login_state === 'pending') return '账号正在验证。未完成的步骤过期后可重新发起。'
  return ''
})
const decisions = {
  'confirm-recovery': { label: '已核实账号恢复', message: '仅在已到平台核实同一账号可以正常使用后确认。系统将记录核验人和时间，保留原有停用状态和等待时间。' },
  enable: { label: '启用账号', message: '启用后仍需满足账号授权、登录状态与请求额度要求。' },
  disable: { label: '停用账号', message: '立即阻止后续采集请求，保留已加密的登录会话。' },
  logout: { label: '注销会话', message: '清除本地会话并请求平台注销。当前连接仍在使用时会先停用，连接结束后需再次注销。' },
  'confirm-logout': { label: '已核实设备退出', message: '仅在已到平台确认对应设备会话终止后操作。此操作会记录核验人和时间。' },
  release: { label: '已确认退出并回收', message: '请确认原执行进程已退出且平台连接已经关闭。仍在运行时请勿回收。' },
}
const titles = computed(() => ({
  start: '登录平台', code: '验证登录', password: '二次验证', confirm: '核对身份',
  grants: '目标授权', decision: decisions[decision.value]?.label,
}))
const delivery = computed(() => ({
  app: '请查看平台应用内的验证码。', sms: '请查看手机短信中的验证码。', email: '请查看邮件中的验证码。',
}[challenge.value?.delivery] || '请按平台提示查看验证码。'))
const primaryText = computed(() => ({
  start: '发起登录', code: '继续验证', password: '验证', confirm: '确认绑定', grants: '保存授权',
  decision: decisions[decision.value]?.label,
}[mode.value]))
const complete = computed(() => {
  if (mode.value === 'start') return Boolean(identifier.value && password.value)
  if (mode.value === 'code' || mode.value === 'password') return Boolean(value.value)
  if (mode.value === 'grants') return grants.value.every(row => row.user_id && row.target && row.operation)
  return true
})

/** """切换操作面板，避免上一操作的错误信息进入下一步。""" */
function enter(next) {
  error.value = ''
  mode.value = next
  emit('editing', next !== 'overview')
}

/** """离开验证步骤时清除本地输入，并按原挑战撤销未完成的验证。""" */
function clearLogin() {
  identifier.value = password.value = value.value = ''
  const id = challenge.value?.challenge_id
  challenge.value = null
  if (id) return actionApi.accountAuth(props.account.id, 'cancel', { challenge_id: id }).catch(() => {})
}

/** """退出操作并清除临时授权编辑。""" */
async function back() {
  if (busy.value) return
  busy.value = true
  const refresh = Boolean(challenge.value)
  await clearLogin()
  grants.value = []
  busy.value = false
  enter('overview')
  if (refresh && active) emit('changed')
}

/** """影响采集的操作先获取引用摘要。""" */
async function decide(action) {
  busy.value = true
  error.value = ''
  try {
    impact.value = ['logout', 'disable'].includes(action) ? (await actionApi.getAccountImpact(props.account.id)).data : null
    decision.value = action
    if (active) enter('decision')
  } catch (err) { error.value = err.message || '无法获取影响范围' }
  finally { busy.value = false }
}

/** """通过已有用户列表按页加载可用执行人，不缓存其他用户资料。""" */
async function loadSubjects() {
  if (subjectLoading.value || !canListUsers.value || !hasPerm(perm.authorize)) return
  subjectLoading.value = true
  try {
    const { data } = await systemApi.getUsers({ page: subjectPage.value + 1, page_size: 100 })
    if (!active || !canListUsers.value || mode.value !== 'grants') return
    subjects.value.push(...data.items.filter(user =>
      user.enabled && (!user.expired_at || Date.parse(user.expired_at) > Date.now())
    ).map(({ uuid, display_name, username }) => ({ uuid, display_name, username })))
    subjectPage.value += 1
    moreUsers.value = subjectPage.value < data.total_pages
  } catch {
    error.value = '用户列表暂时不可用，仍可输入准确的用户 ID。'
  } finally { subjectLoading.value = false }
}

/** """只在打开授权编辑时读取目标。""" */
async function editGrants() {
  busy.value = true
  try {
    const { data } = await actionApi.getAccountGrants(props.account.id)
    if (!active) return
    grants.value = data.grants.map(row => ({ ...row }))
    grantVersion.value = data.auth_version
    enter('grants')
    if (canListUsers.value && !subjects.value.length) loadSubjects()
  } catch (err) { error.value = err.message || '授权加载失败' }
  finally { busy.value = false }
}

/** """新增时默认选择当前用户和平台允许的第一项操作。""" */
function addGrant() {
  const user = getAuthState().user
  grants.value.push({ user_id: user?.uuid || user?.id || '', target: props.account.feedback_site || '', operation: props.account.operations[0] })
}

/**
 * 执行账号操作，按后端返回的下一步更新界面。
 * @param {string} action 当前操作。
 * @param {object} [payload] 仅本次请求需要的数据。
 */
async function perform(action, payload) {
  if (busy.value) return
  const id = props.account.id
  busy.value = true
  error.value = ''
  try {
    let result
    if (action === 'grants') result = await actionApi.setAccountGrants(id, payload)
    else if (['enable', 'disable'].includes(action)) result = await actionApi.setAccountEnabled(id, action === 'enable')
    else if (action === 'release') result = await actionApi.releaseAccount(id, props.account.revision)
    else result = await actionApi.accountAuth(id, action, payload)
    const data = result.data
    if (data?.challenge_id) {
      challenge.value = data
      if (active) enter(data.step)
      else await clearLogin()
      return
    }
    if (!active) return
    challenge.value = null
    if (data?.step === 'unconfirmed') ElMessage.warning('本地会话已清除，远端注销需人工核验')
    else if (data?.is_busy) ElMessage.warning('账号使用中，未进行远端检查')
    else ElMessage.success(action === 'check' ? '账号检查通过' : '账号操作已完成')
    grants.value = []
    enter('overview')
    emit('changed')
  } catch (err) {
    if (!active) return
    const message = err.message || '操作失败，请刷新账号状态后重试'
    if (action === 'verify') {
      await clearLogin()
      enter('start')
    }
    error.value = message
    if (['check', 'logout', 'release'].includes(action)) {
      enter('overview')
      ElMessage.warning(message)
      emit('changed')
    }
  } finally { busy.value = false }
}

/** """按当前步骤构造最小请求，发送后立即清空输入。""" */
function submit() {
  if (!complete.value || busy.value) return
  if (mode.value === 'decision') {
    if (decision.value === 'confirm-recovery') return perform(decision.value, { revision: props.account.revision, verified: true })
    return perform(decision.value)
  }
  if (mode.value === 'grants') return perform('grants', { auth_version: grantVersion.value, grants: grants.value })
  if (mode.value === 'start') {
    const input = { identifier: identifier.value, current_password: password.value }
    password.value = identifier.value = ''
    return perform('start', input)
  }
  if (!challenge.value) return
  const input = { challenge_id: challenge.value.challenge_id, value: mode.value === 'confirm' ? 'confirm' : value.value }
  value.value = ''
  return perform('verify', input)
}

watch([canListUsers, mode], ([allowed, step]) => {
  if (allowed && step === 'grants') return
  subjects.value = []
  subjectPage.value = 0
  moreUsers.value = false
})
watch([canLogin, () => hasPerm(perm.authorize)], ([login, authorize]) => {
  if ((!login && ['start', 'code', 'password', 'confirm'].includes(mode.value)) || (!authorize && mode.value === 'grants')) back()
})
onBeforeUnmount(() => {
  active = false
  clearLogin()
})
</script>

<style scoped>
.account-operations { margin-bottom: 18px; color: var(--el-text-color-primary); font-size: 14px; overflow-wrap: anywhere }
.account-title, .account-actions, .step-actions, .step-heading { display: flex; align-items: center; gap: 10px; flex-wrap: wrap }
.account-title strong, .step-heading strong { font-size: 16px }
.account-actions .el-button, .step-actions .el-button { margin: 0 }
.run-facts { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; padding: 16px; margin: 14px 0; border-radius: 10px; background: var(--el-fill-color-light) }
.run-facts span, .run-facts strong { display: block; line-height: 1.6 }
.run-facts span, .step-copy, .step-heading small { color: var(--el-text-color-secondary); font-size: 13px }
.run-facts strong { font-weight: 500; font-variant-numeric: tabular-nums }
.step-copy, .account-hint, .account-error, .empty-grants { margin: 14px 0; line-height: 1.65 }
.account-hint { background: var(--el-color-warning-light-9); color: var(--el-color-warning-dark-2); border-radius: 8px; padding: 10px 14px }
.account-error { color: var(--el-color-danger) }
.identity { font-size: 20px; letter-spacing: 2px; display: block; margin-bottom: 16px }
.step-actions { margin-top: 18px; justify-content: flex-end }
.grant-row { display: grid; grid-template-columns: 1.1fr 1fr minmax(108px, .75fr) auto; gap: 10px; align-items: end; margin-bottom: 14px }
.grant-row label { display: grid; gap: 5px; min-width: 0; font-size: 13px }
.handheld .step-heading { position: sticky; top: 0; z-index: 3; background: var(--el-bg-color); padding-bottom: 10px }
.handheld .step-heading small { margin-left: auto }
.handheld .back { color: var(--el-color-primary); min-height: 44px; padding-right: 8px; font-size: 16px }
.handheld .account-actions { display: grid; grid-template-columns: 1fr 1fr }
.handheld .account-actions .el-button:only-child { grid-column: 1 / -1 }
.handheld .step-actions { position: sticky; bottom: 0; padding: 12px 0; z-index: 3; background: var(--el-bg-color) }
.handheld .step-actions .el-button { flex: 1 }
.handheld .el-button { min-height: 44px; border-radius: 10px }
.handheld .grant-row { grid-template-columns: 1fr auto; border-bottom: 1px solid var(--el-border-color); padding-bottom: 12px }
.handheld .grant-row label:not(:last-of-type) { grid-column: 1 / -1 }
.handheld :deep(.el-input__wrapper), .handheld :deep(.el-select__wrapper) { min-height: 44px }
.handheld :deep(input) { font-size: 16px }
</style>
