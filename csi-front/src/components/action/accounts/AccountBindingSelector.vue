<template>
  <div v-if="allowed && (choices.length || binding || failed || telegram)" class="account-binding nodrag nopan nowheel" :class="{ mobile }">
    <strong>采集账号</strong>
    <span v-if="failed" role="alert">读取授权失败，请重新加载。</span>
    <span v-else-if="binding && !selection" role="alert">原绑定当前不可用。请核对站点、授权和冷却状态。</span>
    <span v-else-if="telegram && !choices.length && !loading">暂无可用账号。请检查启用状态和「使用凭据」权限。</span>
    <template v-if="mobile">
      <button type="button" :disabled="disabled" class="current-binding" @click="picking = true">
        {{ selection?.label || (binding ? '重新选择' : '选择已授权的目标') }} <span>›</span>
      </button>
      <el-drawer v-model="picking" direction="btt" size="65%" append-to-body title="选择采集账号和目标">
        <button v-for="item in choices" :key="item.key" type="button" class="scope-item"
          :aria-pressed="item.key === selection?.key" @click="choose(item)">
          <strong>{{ item.name }}</strong><span>{{ item.binding.account_target }} · {{ item.operationLabel }}</span>
        </button>
        <button v-if="binding" type="button" class="scope-item" @click="choose(null)">取消账号绑定</button>
      </el-drawer>
    </template>
    <template v-else>
      <el-select :model-value="selection?.key" :disabled="disabled" filterable clearable placeholder="选择已授权的账号和目标"
        @change="choose(choices.find(item => item.key === $event))">
        <el-option v-for="item in choices" :key="item.key" :label="item.label" :value="item.key" />
      </el-select>
      <el-button v-if="binding && !selection" link type="danger" :disabled="disabled" @click="choose(null)">取消账号绑定</el-button>
    </template>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { actionApi } from '@/api/action'
import { hasPerm } from '@/utils/permissionKit'
import { PERM } from '@/utils/permissions'
import { collectorSite } from '@/utils/action/collectionAccount'

const operationNames = { use_credentials: '使用凭据', report_status: '仅反馈状态' }
const props = defineProps({ data: { type: Object, required: true }, disabled: Boolean, mobile: Boolean })
const emit = defineEmits(['change'])
const binding = computed(() => props.data.accountBinding)
const allowed = computed(() => hasPerm(PERM.operations.action.account.use))
const telegram = computed(() => props.data.config?.builtin_key === 'telegram.collect')
const loading = ref(false)
const choices = ref([]), failed = ref(false), picking = ref(false)
const selection = computed(() => choices.value.find(item =>
  item.binding.account_id === binding.value?.account_id &&
  item.binding.account_target === binding.value?.account_target &&
  item.binding.account_operation === binding.value?.account_operation
))

watch([() => collectorSite(props.data), allowed], async ([site, permitted], _, onCleanup) => {
  let stale = false
  onCleanup(() => { stale = true })
  choices.value = []
  failed.value = false
  picking.value = false
  if (!site || !permitted) return
  loading.value = true
  try {
    const { data } = await actionApi.getAvailableAccounts(site)
    if (stale) return
    choices.value = data.flatMap(account => account.scopes
      .filter(scope => !telegram.value || (scope.target === 'telegram' && scope.operation === 'use_credentials'))
      .map(scope => ({
      key: JSON.stringify([account.id, scope.target, scope.operation]),
      name: account.account_name,
      operationLabel: operationNames[scope.operation] || scope.operation,
      label: telegram.value ? `${account.account_name} · 使用凭据`
        : `${account.account_name} · ${scope.target} · ${operationNames[scope.operation] || scope.operation}`,
      binding: { account_id: account.id, account_target: scope.target, account_operation: scope.operation },
    })))
  } catch {
    if (!stale) failed.value = true
  } finally {
    if (!stale) loading.value = false
  }
}, { immediate: true })

/** """整组替换选择，不在节点中写入账号详情或认证信息。""" */
function choose(item) {
  if (!allowed.value || props.disabled) return
  emit('change', item?.binding || null)
  picking.value = false
}
</script>

<style scoped>
.account-binding { display: grid; min-width: 0; gap: 8px; padding: 12px 0; color: #334155; font-size: 13px }
.account-binding [role=alert] { color: #b45309 }
.account-binding.mobile { padding: 16px; background: #f8fafc; border-radius: 12px; font-size: 15px }
.current-binding, .scope-item { display: flex; width: 100%; align-items: center; text-align: left; justify-content: space-between; min-height: 48px; color: #1d4ed8; overflow-wrap: anywhere }
.scope-item { flex-direction: column; align-items: flex-start; gap: 6px; border-bottom: 1px solid #e2e8f0; padding: 12px; color: #334155 }
.scope-item[aria-pressed=true] { background: #eff6ff; color: #1d4ed8; border-radius: 10px }
</style>
