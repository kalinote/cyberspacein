<template>
  <component :is="mobile ? MobileSheet : ElDrawer" :model-value="!!uid" :title="mobile ? '群内名片' : '会话内用户资料'"
    :size="mobile ? 'auto' : '380px'" destroy-on-close append-to-body @update:model-value="close">
    <div class="person" :class="{ mobile }">
      <el-skeleton v-if="loading" :rows="5" animated />
      <el-empty v-else-if="!data" description="资料缺失或当前不可见" :image-size="72" />
      <template v-else>
        <header>
          <div class="portrait">
            <img v-if="avatar" :src="avatar" alt="成员头像">
            <el-icon v-else-if="data.is_bot"><Service /></el-icon>
            <template v-else>{{ name.slice(0, 1) }}</template>
          </div>
          <div>
            <h2>{{ name }} <el-icon v-if="data.verified"><CircleCheckFilled /></el-icon></h2>
            <p>{{ data.username ? '@' + data.username + ' · ' : '' }}ID {{ data.user_id }}</p>
          </div>
        </header>
        <div class="chips">
          <el-tag v-if="data.is_bot">机器人</el-tag>
          <el-tag v-if="data.role" type="primary">{{ memberRoles[data.role] || '角色未知' }}</el-tag>
          <el-tag type="info">{{ memberStates[data.status] || '暂无成员关系' }}</el-tag>
        </div>
        <p class="context"><el-icon><User /></el-icon> {{ info.conversation_name }}</p>
        <dl>
          <template v-for="[label, value] in dates" :key="label">
            <dt>{{ label }}</dt><dd>{{ messageDate(value) }}</dd>
          </template>
        </dl>
        <small>{{ data.has_membership ? '角色与状态以本会话最近一次可见记录为准。' : '只展示当前会话可验证的信息。历史发言不能证明当前成员身份。' }}</small>
        <el-button v-if="hasPerm(PERM.operations.search.entity.execute)" type="primary" class="filter" @click="emit('sender', uid)">
          <el-icon><ChatLineSquare /></el-icon>查看此人发言
        </el-button>
      </template>
    </div>
  </component>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { ElDrawer } from 'element-plus'
import MobileSheet from '@/components/mobile/MobileSheet.vue'
import { messageApi } from '@/api/message'
import { readImage } from '@/api/files'
import { safeMode } from '@/stores/safeMode'
import { messageDate, memberRoles, memberStates } from '@/utils/message'
import { PERM } from '@/utils/permissions'
import { hasPerm } from '@/utils/permissionKit'

const props = defineProps({ uid: String, info: Object, mobile: Boolean })
const emit = defineEmits(['close', 'sender'])
const loading = ref(false), data = ref(null), avatar = ref('')
const name = computed(() => data.value?.deleted ? '已注销账号' : data.value?.display_name || data.value?.username || '未显示姓名')
const dates = computed(() => [
  ['最后可见发言', data.value?.last_active_at], ['加入时间', data.value?.joined_at], ['离开时间', data.value?.left_at],
  ['首次观察成员', data.value?.first_seen_at], ['最近观察成员', data.value?.last_seen_at], ['资料更新时间', data.value?.profile_at],
].filter(([, value], n) => n === 0 || value))

/** """切换会话、身份或安全模式时中止旧请求，释放仅供本次查看的头像。""" */
watch([() => props.uid, () => props.info.conversation_id, safeMode], async ([uid, cid], previous, cleanup) => {
  data.value = null
  avatar.value = ''
  if (!uid) return
  const controller = new AbortController()
  let url
  cleanup(() => {
    controller.abort()
    if (url) URL.revokeObjectURL(url)
  })
  loading.value = true
  try {
    const response = await messageApi.user(cid, uid, controller.signal)
    if (controller.signal.aborted) return
    data.value = response.data
    loading.value = false
    if (data.value.has_avatar) {
      url = await readImage({ cid, uid }, 'member-avatar', controller.signal)
      if (controller.signal.aborted) URL.revokeObjectURL(url)
      else avatar.value = url
    }
  } catch {
    if (!controller.signal.aborted) loading.value = false
  }
}, { immediate: true })

const close = visible => { if (!visible) emit('close') }
</script>

<style scoped>
.person { padding: 0 4px; font-size: 14px; color: #334155; overflow-wrap: anywhere }
header,.chips,.context,h2 { display:flex; align-items:center; gap:10px }
header { padding-bottom:16px; gap:14px }
.portrait { display:grid; place-items:center; width:64px; height:64px; flex:none; overflow:hidden; border-radius:50%; color:#1d5bc3; font-size:24px; background:#e6f0ff }
.portrait img { width:100%; height:100%; object-fit:cover }
h2 { font-size:19px; font-weight:650; color:#142039; line-height:1.4; margin-bottom:6px }
h2 i,.context i { flex:none; color:#2a82df }
header p,small,dt { color:#64748b }
.context { margin-top:24px; padding-bottom:12px; border-bottom:1px solid #e2e8f0; font-weight:600 }
dl { display:grid; grid-template-columns:auto 1fr; gap:14px 12px; padding:18px 0 }
dd { text-align:right; font-variant-numeric:tabular-nums }
small { display:block; line-height:1.65; font-size:13px }
.filter { width:100%; height:40px; margin-top:20px }
.filter i { margin-right:6px }
.mobile { padding:0; font-size:15px }
.mobile .portrait { width:52px; height:52px }
.mobile .context { margin-top:14px }
.mobile .filter { height:46px; border-radius:12px }
</style>
