<!--
  FunctionalPageHeader - 功能/列表页头部组件
  
  用途：用于列表页面和功能配置页面的头部
  
  适用场景：
  - PlatformList（平台列表）
  - ActionResourceConfig（行动资源配置）
  - ActionHistory（历史行动记录）
  - ActionBlueprintList（行动蓝图列表）
  
  特点：
  - 紧凑的布局设计
  - 支持标题前缀高亮（如"平台"列表）
  - 支持右侧统计卡片或操作按钮
  
  Props:
  - title: 完整标题（当不使用 titlePrefix/titleSuffix 时）
  - titlePrefix: 标题前缀（会被高亮显示）
  - titleSuffix: 标题后缀
  - subtitle: 副标题描述
  - highlightColor: 高亮颜色（默认 'blue-500'）
  - backHandler: 自定义返回处理函数
  
  插槽:
  - title: 自定义标题区域
  - subtitle: 自定义副标题区域
  - actions: 右侧操作区域（如统计卡片）
  
  使用示例：
  <FunctionalPageHeader
    title-prefix="平台"
    title-suffix="列表"
    subtitle="统一管理所有平台信息"
  >
    <template #actions>
      <div class="统计卡片">...</div>
    </template>
  </FunctionalPageHeader>
-->
<template>
  <slot v-if="mobile" name="actions" />
  <BasePageHeader v-else :back-handler="backHandler">
    <div class="min-w-0">
      <slot name="title">
        <h1 class="text-2xl font-bold text-gray-900" :class="{ 'mb-1': subtitle }">
          <span :class="`text-${highlightColor}`">{{ titlePrefix }}</span>{{ titleSuffix || title }}
        </h1>
      </slot>
      <slot name="subtitle">
        <p v-if="subtitle" class="text-sm text-gray-600">{{ subtitle }}</p>
      </slot>
    </div>
    <template #actions><slot name="actions" /></template>
  </BasePageHeader>
</template>

<script setup>
import BasePageHeader from './BasePageHeader.vue'

defineProps({
  // 手机已有全局返回栏，页面只提供操作区。
  mobile: Boolean,
  title: {
    type: String,
    default: ''
  },
  titlePrefix: {
    type: String,
    default: ''
  },
  titleSuffix: {
    type: String,
    default: ''
  },
  subtitle: {
    type: String,
    default: ''
  },
  highlightColor: {
    type: String,
    default: 'blue-500'
  },
  backHandler: {
    type: Function,
    default: null
  }
})
</script>
