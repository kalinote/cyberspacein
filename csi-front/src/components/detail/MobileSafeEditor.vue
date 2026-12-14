<template>
  <section class="revision" aria-label="安全内容修订">
    <div class="revision-bar">
      <button v-for="tab in ['源码', '预览', '高级']" :key="tab" type="button"
        :aria-pressed="mode === tab" @click="mode = tab">{{ tab }}</button>
    </div>
    <textarea v-if="mode === '源码'" v-model="draft" :readonly="!editable" aria-label="安全内容源码"
      autocapitalize="off" autocorrect="off" spellcheck="false" />
    <div v-else-if="mode === '预览'" class="revision-preview article-content" v-html="preview"></div>
    <template v-else>
      <MonacoEditor ref="editor" v-model="draft" :read-only="!editable" :min-height="280" />
      <el-button v-if="editable" class="min-h-11" @click="editor?.formatDocument()">格式化</el-button>
    </template>
    <div class="revision-footer">
      <span>{{ draft.length }} 字符 · {{ editable ? (version ? '修订草稿' : '缺少版本') : '只读' }}</span>
      <el-button v-if="editable" type="primary" :loading="saving" :disabled="!version || !draft.trim()" @click="$emit('save')">保存修订</el-button>
    </div>
  </section>
</template>

<script setup>
import { ref } from 'vue'
import MonacoEditor from '@/components/MonacoEditor.vue'
const draft = defineModel({ type: String, required: true })
defineProps({ editable: Boolean, saving: Boolean, version: Boolean, preview: String })
defineEmits(['save'])
const mode = ref('源码')
const editor = ref()
</script>

<style scoped>
.revision { min-width: 0; }
.revision-bar { display: grid; grid-template-columns: repeat(3, 1fr); background: #eff4fb; padding: 4px; border-radius: 12px; }
.revision-bar button { min-height: 44px; color: #476080; border-radius: 9px; }
.revision-bar [aria-pressed=true] { background: white; color: #1759be; font-weight: 600; }
.revision textarea,.revision-preview { display: block; width: 100%; height: clamp(180px, 35dvh, 480px); margin: 10px 0; overflow: auto; overflow-wrap: anywhere; border-radius: 10px; border: 1px solid #d0dbea; padding: 12px; }
.revision textarea { font: 16px/1.6 monospace; resize: vertical; }
.revision-preview :deep(img) { max-width: 100%; }
.revision-footer { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 6px; color: #526783; font-size: 13px; }
.revision-footer .el-button { min-height: 44px; }
</style>
