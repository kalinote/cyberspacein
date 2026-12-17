<template>
  <article
    class="flex items-start gap-4 bg-white rounded-xl border border-gray-200 shadow-sm hover:shadow-md transition-shadow p-6 cursor-pointer"
    @click="$emit('open')"
  >
    <div class="w-12 h-12 rounded-xl flex items-center justify-center shrink-0 bg-blue-100">
      <Icon :icon="icon" class="text-2xl text-blue-600" />
    </div>
    <div class="flex-1 min-w-0 wrap-anywhere">
      <div class="flex items-center flex-wrap gap-x-3 gap-y-1 mb-2">
        <h3 class="text-lg font-bold text-gray-900">{{ title }}</h3>
        <el-tag :type="tone" size="small">{{ status }}</el-tag>
      </div>
      <slot name="description" />
      <div class="flex items-center flex-wrap gap-x-6 gap-y-2 text-sm text-gray-700">
        <slot />
      </div>
    </div>
    <el-button type="primary" link class="shrink-0" :aria-label="action + ' · ' + title" @click.stop="$emit('open')">
      <template #icon><Icon :icon="actionIcon" /></template>
      {{ action }}
    </el-button>
  </article>
</template>

<script setup>
import { Icon } from '@iconify/vue'

defineProps({
  icon: String,
  title: String,
  status: String,
  tone: String,
  action: String,
  actionIcon: { type: String, default: 'mdi:eye' }
})
defineEmits(['open'])
</script>
