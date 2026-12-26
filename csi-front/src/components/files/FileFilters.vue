<template>
  <form class="file-filters" @submit.prevent="$emit('apply', { ...form })">
    <label v-if="orphans && !references">关联状态<select v-model="form.is_orphan"
      @change="form.is_orphan === true && Object.assign(form, { owner_type: '', role: '', platform: '' })">
      <option value="">全部文件</option><option :value="true">仅游离文件</option><option :value="false">仅已关联文件</option>
    </select></label>
    <label>来源<select v-model="form.owner_type" :disabled="form.is_orphan === true"><option value="">所有来源</option>
      <option v-for="owner in owners" :key="owner" :value="owner">{{ sourceKinds[owner] }}</option>
    </select></label>
    <label>用途<select v-model="form.role" :disabled="form.is_orphan === true"><option value="">所有用途</option>
      <option v-for="(label, key) in roles" :key="key" :value="key">{{ label }}</option>
    </select></label>
    <label v-if="references">归档状态<select v-model="form.archive_status"><option value="">全部状态</option>
      <option v-for="(label, key) in archiveLabels" :key="key" :value="key">{{ label }}</option>
    </select></label>
    <label v-else>对象状态<select v-model="form.status"><option value="">全部状态</option>
      <option v-for="(label, key) in fileLabels" :key="key" :value="key">{{ label }}</option>
    </select></label>
    <label>平台<input v-model="form.platform" :disabled="form.is_orphan === true" maxlength="120" placeholder="平台全名" /></label>
    <label>最小大小（MiB）<input v-model="form.size_min" type="number" step="any" min="0" placeholder="不限" /></label>
    <label>最大大小（MiB）<input v-model="form.size_max" type="number" step="any" min="0" placeholder="不限" /></label>
    <label>登记开始日期<input type="date" v-model="form.start" /></label>
    <label>登记结束日期<input type="date" v-model="form.end" /></label>
    <details>
      <summary>分辨率、时长与格式</summary>
      <div>
        <label>最小宽度（px）<input v-model="form.width_min" type="number" min="0" placeholder="不限" /></label>
        <label>最小高度（px）<input v-model="form.height_min" type="number" min="0" placeholder="不限" /></label>
        <label>最短时长（秒）<input v-model="form.duration_min" type="number" min="0" step="any" placeholder="不限" /></label>
        <label>最长时长（秒）<input v-model="form.duration_max" type="number" min="0" step="any" placeholder="不限" /></label>
        <label>MIME 类型<input v-model="form.mime_type" maxlength="120" placeholder="例如 image/jpeg" /></label>
      </div>
    </details>
    <footer>
      <el-button native-type="button" @click="form = { file_type: filters.file_type, is_orphan: '' }">重置条件</el-button>
      <el-button type="primary" native-type="submit">应用筛选</el-button>
    </footer>
  </form>
</template>
<script setup>
import { ref } from 'vue'
import { roles, fileLabels, archiveLabels, sourceKinds } from '@/utils/files'
const props = defineProps({ filters: Object, owners: Array, references: Boolean, orphans: Boolean })
defineEmits(['apply'])
const form = ref({ is_orphan: '', ...props.filters })
</script>
<style scoped>
.file-filters, details div { display: grid; grid-template-columns: repeat(2, minmax(0,1fr)); gap: 15px; color: #475569; font-size: 13px; }
label { display: grid; gap: 6px; min-width: 0; }
summary { cursor: pointer; color: #2563eb; padding: 5px 0; }
details, footer { grid-column: 1 / -1; }
details div { margin: 12px 0 0; }
input,select { display: block; border: 1px solid #d7dfe9; border-radius: 8px; width: 100%; min-width: 0; height: 39px; padding: 0 10px; color: #162d48; background: white; }
footer { border-top: 1px solid #edf1f6; padding-top: 14px; display: flex; justify-content: flex-end; }
@media(max-width:767px) { input,select,footer :deep(button) { font-size: 16px; min-height: 44px; } footer { position: sticky; bottom: 0; background: white; } footer :deep(button) { flex: 1; } }
</style>
