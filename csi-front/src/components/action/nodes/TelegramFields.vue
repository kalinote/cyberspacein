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
        <el-select :model-value="mode" :disabled="disabled" @change="emit('change', 'telegram_mode', $event)">
          <el-option v-for="opt in options.telegram_mode" :key="opt.value" v-bind="opt" />
        </el-select>
      </label>
      <small v-if="verify">只核验普通用户会话，不连接存储。填写公开用户名可同时查询会话 ID。</small>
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
      <label v-if="mode === 'refresh'">已知用户 ID（留空仅刷新会话）
        <el-select multiple filterable allow-create default-first-option :multiple-limit="50"
          :model-value="data.user_ids" :disabled="disabled" placeholder="输入正整数后回车"
          @change="emit('change', 'user_ids', $event)" />
      </label>
      <small v-if="mode === 'refresh' && data.user_ids?.length">只匹配本次可见名单中的用户。未匹配到的 ID 不更新资料。</small>
    </section>
    <section v-if="!mobile || step === 2" class="tg-group">
      <div class="tg-budget">
        <label v-if="!verify && (mode !== 'refresh' || data.user_ids?.length)">{{ messages ? '消息上限' : '成员上限' }}
          <el-input-number :model-value="data[budgetField]" :min="1" :max="messages ? 500 : 200"
            :precision="0" :disabled="disabled" controls-position="right"
            @change="emit('change', budgetField, $event)" />
        </label>
        <label>运行秒数
          <el-input-number :model-value="data.max_runtime_seconds" :min="10" :max="300" :precision="0"
            :disabled="disabled" controls-position="right" @change="emit('change', 'max_runtime_seconds', $event)" />
        </label>
      </div>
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
const messages = computed(() => ['history', 'incremental'].includes(mode.value))
const budgetField = computed(() => messages.value ? 'max_messages' : 'max_members')
const scopeField = computed(() => ({ members: 'member_filter', incremental: 'incremental_start' })[mode.value])
const warning = computed(() => {
  if (!verify.value && !/^-[1-9][0-9]{0,18}$/.test(props.data.conversation_id || '')) return '需要带负号的会话 ID。可先核验公开用户名。'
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
