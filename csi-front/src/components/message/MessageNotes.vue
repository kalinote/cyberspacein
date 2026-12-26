<template>
  <section class="notes">
    <header><h2>内容<span>标注</span></h2>
      <button v-if="hasPerm(ops.create)" class="add" @click="emit('add')"><Icon icon="mdi:plus"/>添加标注</button>
    </header>
    <p v-if="!hasPerm(ops.read)">无标注查看权限</p>
    <button v-else-if="error" @click="emit('change')">载入失败，点击重试</button>
    <template v-else>
      <p>共 {{ notes.length }} 条标注</p>
      <div class="note-list">
        <MarkingCard v-for="n in notes" :key="n.id" :marking="n" :is-active="active === n.meta.message_uuid"
          :can-edit="hasPerm(ops.update)" :can-delete="hasPerm(ops.delete)" @update="update" @delete="remove">
          <template #source>
            <button class="locator" :class="n.meta.color" @click="emit('locate', n.meta.message_uuid)">
              <span>{{ n.meta.sender }} · {{ messageDate(n.meta.date, 'time') }}</span>
              <span><Icon icon="mdi:map-marker-outline"/>{{ n.meta.attachment_stale ? '原附件已变更' : n.meta.content_stale ? '原文已变更' : '定位消息' }}</span>
            </button>
          </template>
        </MarkingCard>
        <el-empty v-if="!notes.length" :image-size="70" description="暂无标注" />
      </div>
    </template>
    <p v-if="hasPerm(ops.create)" class="hint"><Icon icon="mdi:information-outline" />选中消息文字可添加标注</p>
  </section>
</template>

<script setup>
import { ElMessageBox } from 'element-plus'
import { Icon } from '@iconify/vue'
import MarkingCard from '@/components/marking/MarkingCard.vue'
import { PERM } from '@/utils/permissions'
import { hasPerm } from '@/utils/permissionKit'
import { annotationApi } from '@/api/annotation'
import { messageDate } from '@/utils/message'

defineProps({ notes: { type: Array, required: true }, active: String, error: Boolean })
const emit = defineEmits(['change', 'locate', 'add'])
const ops = PERM.operations.target.annotation

/** """只更新标注正文，保留消息及选区信息。""" */
async function update(id, content) {
  try {
    await annotationApi.update(id, { content })
    emit('change')
  } catch { /* 请求层统一提示 */ }
}

/** """删除前仅确认当前标注，不改变原消息。""" */
async function remove(id) {
  try {
    await ElMessageBox.confirm('确定删除这条标注吗？原消息将保留。', '删除标注', { type: 'warning' })
    await annotationApi.delete(id)
    emit('change')
  } catch { /* 取消时保留标注 */ }
}
</script>

<style scoped>
.notes { height:100%; min-height:0; display:flex; flex-direction:column; padding:16px; background:white; border:1px solid #e0e6ef; border-radius:12px; color:#172238 }
header,.locator,.locator span,button,.hint { display:flex; align-items:center; justify-content:space-between; gap:4px }
header { flex-wrap:wrap }
h2 { font-size:19px; font-weight:700 }
h2 span,button { color:#2878e9 }
button { font-size:13px; cursor:pointer }
p { color:#64748b; font-size:13px; margin:10px 0 }
.hint { justify-content:flex-start; margin-bottom:0 }
.note-list { overflow:auto; flex:1; padding:2px; min-height:140px; overflow-wrap:anywhere }
.locator { flex-wrap:wrap; width:100%; font-size:12px; margin-bottom:6px }
.locator span:first-child { color:#334155; border-left:3px solid #facc15; padding-left:6px }
.locator.green span:first-child { border-color:#22c55e }
.notes :deep(.marking-card) { padding:12px; box-shadow:none }
.notes :deep(.marking-content div) { font-size:14px; min-height:32px; padding:5px 0 }
@media(max-width:1023px){.notes{ padding:0; border:none; max-height:70dvh }.locator,.add{ min-height:44px }}
</style>
