<template>
  <section class="space-y-3 text-sm break-words">
    <h3 class="font-semibold text-slate-900">核对结论 · {{ item.id }}</h3>
    <p>{{ item.text }}</p>
    <p v-if="item.verification"><b>核实方式</b>　{{ item.verification }}</p>
    <p v-if="item.reasoning"><b>判断依据</b>　{{ item.reasoning }}</p>
    <p v-if="item.gap"><b>信息缺口</b>　{{ item.gap }}</p>
    <p v-if="item.next_action"><b>继续验证</b>　{{ item.next_action }}</p>
    <template v-for="[key, title] in relations" :key="key">
      <h4 v-if="item[key]?.length" :class="key === 'evidence' ? 'text-blue-800' : 'text-amber-800'">{{ title }} · {{ item[key].length }}</h4>
      <div v-for="(citation, index) in item[key]" :key="index" class="rounded-xl bg-slate-50 p-3 space-y-2">
        <div class="flex flex-wrap justify-between gap-2">
          <a :href="investigationSourceLink(citation)" target="_blank" rel="noopener noreferrer" class="text-blue-700">
            {{ kinds[citation.kind] }}原文 ↗
          </a>
          <span class="text-xs text-slate-500 break-all">版本 {{ citation.version }}</span>
        </div>
        <p v-for="check in checks.filter(row => row.relation === key && row.index === index)" :key="check.code" class="text-sm text-red-700">{{ check.message }}</p>
        <blockquote class="whitespace-pre-wrap border-l-2 pl-3 leading-6" :class="key === 'evidence' ? 'border-blue-400' : 'border-amber-500'">{{ citation.quote }}</blockquote>
        <div class="text-xs text-slate-500 break-all">
          {{ citation.id }}
          <span v-if="citation.section"> · 章节 {{ citation.section }}</span>
          <span v-if="citation.node_id"> · 节点 {{ citation.node_id }}</span>
          <span v-if="citation.edge_id"> · 边 {{ citation.edge_id }}</span>
          · {{ citation.field }} 第 {{ citation.offset + 1 }} 字起
        </div>
      </div>
    </template>
    <p v-if="!item.evidence?.length" class="text-slate-600">暂无可核对的正向依据</p>
  </section>
</template>

<script setup>
import { investigationSourceLink } from '@/utils/agent/investigation'

const kinds = { article: '文章', forum: '论坛', post: '帖子', wiki: 'Wiki', evidence: '证据链' }
const relations = [['evidence', '依据'], ['counterevidence', '反证']]
defineProps({ item: { type: Object, required: true }, checks: { type: Array, default: () => [] } })
</script>
