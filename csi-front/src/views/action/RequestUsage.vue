<template>
  <details v-if="usage" class="usage" :open="!mobile">
    <summary>
      {{ usage.offline ? '离线模拟' : 'SDK 请求' }} {{ usage.total }} / {{ usage.limit }}
      · 剩余 {{ usage.remaining }} 次
    </summary>
    <p v-if="budget">模板请求 {{ usage.total }} / {{ budget }} 次 · 剩余 {{ budget - usage.total }} 次</p>
    <progress :value="usage.total" :max="usage.limit" aria-label="SDK 请求额度使用量"></progress>
    <dl>
      <div v-for="row in usage.rows" :key="row.label"><dt>{{ row.label }}</dt><dd>{{ row.count }}</dd></div>
    </dl>
    <small>已发送 HTTP 请求 {{ usage.sent }} 次。{{ usage.offline ? "试跑仅回放本地样本。" : "跳转单独计数，连接失败也会消耗额度。" }}</small>
  </details>
</template>

<script setup>
import { computed } from 'vue'
import { siteRequests } from '@/utils/runtimeCenter'

const props = defineProps({ stats:Object, mobile:Boolean, budget:Number })
const usage = computed(() => siteRequests(props.stats))
</script>

<style scoped>
.usage{margin:10px 0;padding:12px;border-radius:10px;background:#eff6ff;color:#23476e}
.usage summary{cursor:pointer;font-weight:600}
.usage progress{width:100%;height:8px;accent-color:#2563ab}
.usage dl{display:flex;justify-content:space-between;margin:10px 0}
.usage dt{font-size:13px}
.usage dd{margin:0;font-weight:600;font-variant-numeric:tabular-nums}
@media(max-width: 767px){
  .usage summary{padding:8px 0}
  .usage dl{display:block}
  .usage dl div{display:flex;justify-content:space-between;border-bottom:1px solid #d7e6f8;padding:8px 0}
}
</style>
