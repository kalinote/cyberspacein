<template>
  <details class="w-full">
    <summary class="cursor-pointer text-sm font-medium">运行预算（可选）</summary>
    <p class="text-xs text-gray-500 my-2">{{ workspace ? '留空不额外限制。修改仅影响后续运行。' : '本轮只能收紧工作区上限。达到任一上限将停止新调用。' }}</p>
    <div class="grid gap-x-3 gap-y-2 grid-cols-1 sm:grid-cols-2">
      <label v-for="[field, label] in budgetFields" :key="field" class="flex flex-col gap-1 text-xs">
        {{ label }}
        <el-input-number v-model="values[field]" :min="1" :max="1e15" :precision="0"
          :controls="false" :aria-label="label" placeholder="未指定" style="width:100%" />
      </label>
    </div>
  </details>
</template>

<script setup>
import { budgetFields } from '@/utils/agent/investigation'

defineProps({ workspace: Boolean })
const values = defineModel({ type: Object, required: true })
</script>
