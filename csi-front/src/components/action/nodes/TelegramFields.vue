<template>
  <section class="telegram-fields nodrag nopan nowheel" :class="{ mobile }">
    <nav v-if="mobile" aria-label="Telegram 参数步骤">
      <button v-for="(title, index) in steps" :key="title" type="button"
        :aria-current="index === step ? 'step' : undefined" @click="step = index">{{ index + 1 }} {{ title }}</button>
    </nav>
    <section v-if="!mobile || step === 0" class="tg-group">
      <AccountBindingSelector v-if="showAccount" :data="data" :disabled="disabled" :mobile="mobile"
        @change="emit('change', 'accountBinding', $event)" />
      <label>采集任务
        <el-select :model-value="mode" :disabled="disabled" @change="setMode">
          <el-option v-for="opt in options.telegram_mode" :key="opt.value" v-bind="opt" />
        </el-select>
      </label>
      <small v-if="verify">只核验普通用户会话，不连接存储。填写公开用户名可同时查询会话 ID。</small>
      <template v-else-if="media">
        <small>使用原采集账号处理已入库的媒体。不要连接下游，历史进度保持不变。</small>
        <el-checkbox :model-value="data.media_enabled" :disabled="disabled"
          @change="emit('change', 'media_enabled', $event)">启用媒体补采</el-checkbox>
        <el-checkbox :model-value="data.media_dry_run !== false" :disabled="disabled"
          @change="emit('change', 'media_dry_run', $event)">仅预演范围，不下载</el-checkbox>
      </template>
      <small v-else-if="recheck">只复查已经入库的消息。连接「最终实体存储」，独立续跑，缺号不作删除处理。</small>
      <small v-else>连接「最终实体存储」。附件只保存元数据。</small>
    </section>
    <section v-if="!mobile || step === 1" class="tg-group">
      <label v-if="!verify">会话 ID
        <el-input :model-value="data.conversation_id" :disabled="disabled" placeholder="带负号的群或频道 ID"
          @input="emit('change', 'conversation_id', $event.trim())" />
      </label>
      <label>公开用户名（可选）
        <el-input :model-value="data.conversation_username" :disabled="disabled" placeholder="@频道或群用户名"
          @input="emit('change', 'conversation_username', $event.trim())" />
      </label>
      <small v-if="warning" role="alert">{{ warning }}</small>
      <template v-if="media || recheck">
        <label>{{ media ? '补采范围' : '复查范围' }}
          <el-select :model-value="selection" :disabled="disabled" @change="setSelection">
            <el-option label="指定消息 ID" value="ids" />
            <el-option label="发布时间段" value="window" />
            <el-option v-if="recheck" label="最近已入库的消息" value="recent" />
            <el-option v-if="media" label="仅会话头像" value="avatar" />
            <el-option v-if="media" label="指定成员头像" value="users" />
          </el-select>
        </label>
        <label v-if="selection === 'ids' || selection === 'users'">{{ selection === 'users' ? '用户 ID（最多 20 个）' : '消息 ID' }}
          <el-select multiple filterable allow-create default-first-option :multiple-limit="idLimit"
            :model-value="data[idField] || []" :disabled="disabled" placeholder="输入编号，回车确认"
            @change="emit('change', idField, [...new Set($event.flatMap(v => v.split(/[，,\s]+/)).filter(Boolean))])" />
          <small v-if="selection === 'users'">需有本会话可见的头像记录。只归档仍能核实的成员头像。</small>
        </label>
        <label v-if="selection === 'recent'">最近条数
          <el-input-number :model-value="data.recheck_recent" :min="1" :max="5000" :precision="0"
            :disabled="disabled" controls-position="right" @change="emit('change', 'recheck_recent', $event)" />
        </label>
        <template v-if="selection === 'window'">
          <label v-for="key in ['start_time', 'end_time']" :key="key">
            {{ key === 'start_time' ? '开始 UTC（含）' : '结束 UTC（不含）' }}
            <input type="datetime-local" step="1" :value="Number.isInteger(data[key]) ? new Date(data[key] * 1000).toISOString().slice(0,19) : ''"
              :disabled="disabled" @change="emit('change', key, $event.target.value ? Date.parse($event.target.value + 'Z') / 1000 : '')" />
          </label>
          <small v-if="media">仅处理此时间段内的已入库消息。每轮最多检查 100 条，重复执行会接续筛选。</small>
          <el-checkbox v-if="media" :model-value="data.media_periodic" :disabled="disabled"
            @change="emit('change', 'media_periodic', $event)">允许通过行动计划重复执行</el-checkbox>
        </template>
        <small v-if="recheck">每次按消息上限倒序处理。到达范围末尾后，再次执行会开始新一轮。</small>
      </template>
      <template v-if="media">
        <label v-if="!['avatar', 'users'].includes(selection)">媒体类型
          <el-select multiple :model-value="data.media_types || []" :disabled="disabled" placeholder="选择要归档的媒体"
            @change="emit('change', 'media_types', $event)">
            <el-option v-for="type in types" :key="type" :value="type" :label="messageKindLabel(type)" />
          </el-select>
        </label>
        <el-checkbox :model-value="data.media_retry" :disabled="disabled" @change="retryChanged">包含到期的可重试失败</el-checkbox>
        <el-select v-if="data.media_retry" multiple :model-value="data.media_reasons || []" :disabled="disabled"
          placeholder="全部可重试原因" @change="emit('change', 'media_reasons', $event)">
          <el-option v-for="(label, value) in retryReasons" :key="value" :value="value" :label="label" />
        </el-select>
      </template>
      <template v-if="mode === 'history'">
        <el-checkbox :model-value="data.all_history" :disabled="disabled"
          @change="emit('change', 'all_history', $event)">回补全部可见历史，按轮限量</el-checkbox>
        <small>从新到旧读取。再次运行会接着读更早的消息，获取新消息请选择“增量追新”。</small>
        <template v-if="!data.all_history">
          <label v-for="field in ['start_time', 'end_time']" :key="field">
            {{ field === 'start_time' ? '从（含）' : '到（不含）' }}
            <el-date-picker type="datetime" :model-value="Number.isInteger(data[field]) ? new Date(data[field] * 1000) : null"
              :disabled="disabled" placeholder="本机时间" @change="emit('change', field, $event ? Math.floor($event.getTime() / 1000) : '')" />
          </label>
        </template>
      </template>
      <label v-if="scopeField">{{ mode === 'members' ? '可见名单范围' : '首次追新起点' }}
        <el-select :model-value="data[scopeField]" :disabled="disabled" @change="emit('change', scopeField, $event)">
          <el-option v-for="opt in options[scopeField]" :key="opt.value" v-bind="opt" />
        </el-select>
      </label>
      <small v-if="mode === 'incremental'">延续基线需要先成功写入一批全部可见历史。选择从现在开始时，首次运行只记录起点。</small>
      <small v-if="mode === 'members'">只读取账号可见的名单。平台限制可见范围时，结果可能不完整。</small>
      <el-checkbox v-if="mode === 'refresh'" :model-value="data.refresh_pins" :disabled="disabled"
        @change="emit('change', 'refresh_pins', $event)">核对最近 10 条置顶消息</el-checkbox>
      <label v-if="mode === 'refresh'">已知用户 ID（留空仅刷新会话）
        <el-select multiple filterable allow-create default-first-option :multiple-limit="50"
          :model-value="data.user_ids" :disabled="disabled" placeholder="输入正整数后回车"
          @change="emit('change', 'user_ids', $event)" />
      </label>
      <small v-if="mode === 'refresh' && data.user_ids?.length">只匹配本次可见名单中的用户。未匹配到的 ID 不更新资料。</small>
    </section>
    <section v-if="!mobile || step === 2" class="tg-group">
      <div class="tg-budget">
        <template v-if="media">
          <label v-for="[key,title,initial,min,max] in budgets" :key="key">{{ title }}
            <el-input-number :model-value="data[key] ?? initial" :min="min" :max="max" :precision="0"
              :disabled="disabled" controls-position="right" @change="emit('change', key, $event)" />
          </label>
        </template>
        <label v-else-if="!verify && (mode !== 'refresh' || data.user_ids?.length)">{{ messages ? '消息上限' : '成员上限' }}
          <el-input-number :model-value="data[budgetField]" :min="1" :max="messages ? 500 : 200"
            :precision="0" :disabled="disabled" controls-position="right"
            @change="emit('change', budgetField, $event)" />
        </label>
        <label v-if="media && selection === 'users'">核验名单上限
          <el-input-number :model-value="data.max_members" :min="1" :max="200" :precision="0"
            :disabled="disabled" controls-position="right" @change="emit('change', 'max_members', $event)" />
        </label>
        <label>运行秒数
          <el-input-number :model-value="data.max_runtime_seconds" :min="10" :max="300" :precision="0"
            :disabled="disabled" controls-position="right" @change="emit('change', 'max_runtime_seconds', $event)" />
        </label>
      </div>
      <small v-if="media">{{ data.media_dry_run !== false ? '本次只会预演。' : '将写入私有文件库。' }}已归档的位置自动跳过，失败重试同样计入总量。</small>
      <small v-if="mobile">{{ options.telegram_mode?.find(item => item.value === mode)?.label }} · {{ data.conversation_id || data.conversation_username || '当前账号' }}</small>
    </section>
    <footer v-if="mobile">
      <button type="button" :disabled="!step" @click="step--">上一步</button>
      <button v-if="step < 2" type="button" @click="step++">下一步</button>
      <span v-else>参数已同步到节点</span>
    </footer>
  </section>
</template>

<script setup>
import { computed, ref } from 'vue'
import AccountBindingSelector from '@/components/action/accounts/AccountBindingSelector.vue'
import { messageKindLabel } from '@/utils/message'

const props = defineProps({
  data: { type: Object, required: true }, disabled: Boolean, mobile: Boolean,
  showAccount: { type: Boolean, default: true },
})
const emit = defineEmits(['change'])
const steps = ['账号', '范围', '预算']
const step = ref(0)
const options = computed(() => Object.fromEntries(props.data.config.inputs.map(i => [i.name, i.options])))
const mode = computed(() => props.data.telegram_mode || 'verify')
const verify = computed(() => mode.value === 'verify')
const media = computed(() => mode.value === 'media_backfill')
const types = ['image', 'video', 'audio', 'voice', 'file', 'video_note', 'sticker', 'animation']
const retryReasons = { network: '网络中断', storage: '存储失败', reference: '临时引用失效' }
const budgets = [
  ['media_limit', '位置数', 5, 1, 20], ['media_retries', '追加重试', 1, 0, 1],
  ['media_file_mb', '单文件 MiB', 20, 1, 64], ['media_total_mb', '总量 MiB', 50, 1, 256]
]
const recheck = computed(() => mode.value === 'recheck')
const selection = ref(props.data.media_avatar ? 'avatar' : props.data.media_user_ids?.length ? 'users'
  : props.data.recheck_recent ? 'recent' : Number.isInteger(props.data.start_time) ? 'window' : 'ids')
const idField = computed(() => recheck.value ? 'recheck_ids' : selection.value === 'users' ? 'media_user_ids' : 'media_ids')
const idLimit = computed(() => recheck.value ? 500 : selection.value === 'users' ? 20 : 100)

/** """切换范围时清空互斥条件，头像只允许图片。""" */
function setSelection(value) {
  selection.value = value
  emit('change', 'media_avatar', value === 'avatar')
  emit('change', 'media_periodic', false)
  emit('change', 'media_ids', [])
  emit('change', 'media_user_ids', [])
  emit('change', 'recheck_ids', [])
  emit('change', 'recheck_recent', value === 'recent' ? 50 : null)
  emit('change', 'start_time', '')
  emit('change', 'end_time', '')
  if (['avatar', 'users'].includes(value)) emit('change', 'media_types', ['image'])
}

/** """从历史任务切换时不沿用全量标记和时间窗。""" */
function setMode(value) {
  if (value === mode.value) return
  if (['media_backfill', 'recheck'].includes(value) || media.value || recheck.value) {
    setSelection('ids')
    emit('change', 'all_history', false)
    emit('change', 'media_enabled', false)
    emit('change', 'media_dry_run', true)
  }
  emit('change', 'telegram_mode', value)
}

/** """关闭重试时不保留隐藏的筛选值。""" */
function retryChanged(value) {
  emit('change', 'media_retry', value)
  if (!value) emit('change', 'media_reasons', [])
}
const messages = computed(() => ['history', 'incremental', 'recheck'].includes(mode.value))
const budgetField = computed(() => messages.value ? 'max_messages' : 'max_members')
const scopeField = computed(() => ({ members: 'member_filter', incremental: 'incremental_start' })[mode.value])
const warning = computed(() => {
  if (!verify.value && !/^-[1-9][0-9]{0,18}$/.test(props.data.conversation_id || '')) return '需要带负号的会话 ID。可先核验公开用户名。'
  if (media.value || recheck.value) {
    const data = props.data
    const ids = data[idField.value] || []
    if (media.value && !data.media_enabled) return '请先在账号步骤启用媒体补采。'
    if (selection.value === 'ids' && (!ids.length || ids.length > idLimit.value || ids.some(v => !/^[1-9]\d{0,9}$/.test(v) || +v > 2147483647))) return '请填写有效的消息 ID。'
    if (selection.value === 'users' && (!ids.length || ids.length > 20 || ids.some(v => !/^[1-9]\d{0,18}$/.test(v)))) return '请填写有效的用户 ID。'
    if (selection.value === 'recent' && !data.recheck_recent) return '请指定最近条数。'
    if (selection.value === 'window' && !(Number.isInteger(data.start_time) && data.end_time > data.start_time)) return '请设置有效时间段。'
    if (recheck.value) return ''
    if (!data.media_types?.length) return '请选择媒体类型。'
    if (data.media_file_mb > data.media_total_mb) return '单文件上限不能超过本次总量。'
  }
  if (mode.value === 'history' && !props.data.all_history && !(Number.isInteger(props.data.start_time) && props.data.end_time > props.data.start_time)) return '请设置有效的回补时间段。'
  return ''
})
</script>

<style scoped>
.telegram-fields, .tg-group, label:not(.el-checkbox) { display: grid; min-width: 0; gap: 7px; text-align: left }
.telegram-fields { width: 268px; max-width: 100%; font-size: 13px; color: #334155 }
.tg-group { gap: 10px; padding: 8px 0 }
.tg-group :deep(.el-checkbox) { display: inline-flex; margin: 0; height: auto; min-height: 32px }
.tg-group :deep(.el-checkbox__label) { white-space: normal; line-height: 1.5 }
.mobile .tg-group :deep(.el-checkbox) { min-height: 44px }
.tg-group + .tg-group { border-top: 1px solid #e2e8f0 }
.tg-budget { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px }
.telegram-fields :deep(.el-input-number), .telegram-fields :deep(.el-date-editor.el-input) { width: 100% }
input[type=datetime-local] { width:100%; min-width:0; height:var(--el-component-size,32px); border:1px solid #d5dbe4; border-radius:5px; padding:0 6px; background:white }
small { font-size: 12px; line-height: 1.5; color: #64748b; white-space: normal; overflow-wrap: anywhere }
small[role=alert] { color: #b45309 }
.mobile { width: 100%; gap: 12px; font-size: 15px; --el-component-size: 44px }
.mobile .tg-group { gap: 18px; padding: 12px 2px }
.mobile small { font-size: 14px }
nav, footer { display: flex; align-items: center; justify-content: space-between; gap: 8px }
button { min-height: 44px; padding: 0 12px; border-radius: 10px; background: #f1f5f9; color: #334155 }
button[aria-current], footer button + button { background: #0369a1; color: white }
button:disabled { opacity: .5 }
footer span { color: #047857; font-size: 13px }
</style>
