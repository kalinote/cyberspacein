<template>
  <section class="trial" :class="{ phone: mobile }">
    <h3>与上次试跑对照</h3>
    <p>上次未通过 · {{ previous.message || '未记录原因' }}</p>
    <p v-if="changes?.removed_checks" class="attention">本次少了 {{ changes.removed_checks }} 项标题或正文校验，请核对是否仍覆盖原要求。</p>
    <p v-else-if="expectationsChanged" class="attention">本次调整了预期，问题减少可能与校验条件变化有关。</p>

    <p v-if="changes?.pages_changed">预期列表地址或页序已变化</p>
    <p v-if="changes?.options_changed">输入或其他样本配置已变化</p>
    <details v-if="changes" :open="!mobile && (expectationsChanged || responseCount > 0)">
      <summary>响应变化 {{ responseCount }} 项 · 文章预期变化 {{ expectationCount }} 项</summary>
      <p v-if="!responseCount && !expectationsChanged && !changes.options_changed">两次提交的样本内容一致。</p>
      <div v-for="group in groups" :key="group.label">
        <b>{{ group.label }} · 新增 {{ group.added }} / 修改 {{ group.modified }} / 删除 {{ group.removed }}</b>
        <ul>
          <li v-for="(item, i) in group.items" :key="i">
            <span>{{ actions[item.action] }}</span>
            <span v-if="item.before_page && item.after_page && item.before_page !== item.after_page">列表第 {{ item.before_page }} → {{ item.after_page }} 页</span>
            <span v-else-if="item.before_page || item.after_page">列表第 {{ item.after_page || item.before_page }} 页</span>
            <span v-if="item.fields?.length">{{ item.fields.map(key => fields[key]).join('、') }}</span>
            <code>{{ item.address }}</code>
          </li>
        </ul>
        <small v-if="group.added + group.modified + group.removed > group.items.length">只展示前 {{ group.items.length }} 项变化</small>
      </div>
    </details>
    <details v-if="metrics.length" :open="!mobile">
      <summary>试跑指标 · 上次 → 本次</summary>
      <dl>
        <div v-for="item in metrics" :key="item.label">
          <dt>{{ item.label }}</dt>
          <dd>{{ item.before ?? '—' }} → {{ item.after ?? '—' }}</dd>
          <dd class="delta">{{ item.delta }}</dd>
        </div>
      </dl>
      <small>横线表示该次未记录，变化量只比较两次都有的指标。</small>
    </details>
    <p v-if="!issues && (previous.check || current.check)">有一次未生成完整的对照报告，无法判断各项问题的变化。</p>
    <details v-else-if="issues && issueGroups.length" :open="!mobile">
      <summary>对照问题 · 上次 {{ previous.check.errors }} 项 → 本次 {{ current.check.errors }} 项</summary>
      <small>按报告中的原因与脱敏地址匹配。{{ issues.incomplete ? '报告仅展示部分问题，无法据此确认修复。' : '' }}</small>
      <div v-for="group in issueGroups" :key="group.label">
        <b>{{ group.label }} · {{ group.items.length }} 项</b>
        <ul>
          <li v-for="(issue,i) in group.items" :key="i">
            {{ issue.reason }} <code>{{ issue.url }}</code>
          </li>
        </ul>
      </div>
    </details>
  </section>
</template>

<script setup>
import { computed } from 'vue'
import { trialIssues } from '@/utils/runtimeCenter'

const props = defineProps({ row:{ type:Object, required:true }, mobile:Boolean })
const previous = computed(() => props.row.previous_trial)
const current = computed(() => props.row.result)
const changes = computed(() => props.row.sample_changes)
const actions = { added:'新增', removed:'删除', modified:'修改' }
const fields = { title:'标题', contains:'正文片段' }
const groups = computed(() => [
  { label:'响应', ...changes.value.responses },
  { label:'文章预期', ...changes.value.expectations }
].filter(group => group.items.length))
const responseCount = computed(() => {
  const counts = changes.value.responses
  return counts.added + counts.modified + counts.removed
})
const expectationCount = computed(() => {
  const counts = changes.value.expectations
  return counts.added + counts.modified + counts.removed
})
const expectationsChanged = computed(() => changes.value && (changes.value.pages_changed || expectationCount.value > 0))
const issues = computed(() => trialIssues(previous.value.check, current.value.check))
const issueGroups = computed(() => [
  { label:'仅本次报告', items:issues.value.added },
  { label:'两次均有', items:issues.value.remaining },
  { label:'仅上次报告', items:issues.value.absent }
].filter(group => group.items.length))
const metrics = computed(() => {
  const rows = []
  for (const [section, labels] of [
    ['check', { errors:'对照问题', pages:'列表页', articles:'核对文章', duplicate_count:'重复链接' }],
    ['request_stats', { total:'总请求', listing:'列表请求', detail:'详情请求', media:'媒体请求', auxiliary:'辅助请求', redirect:'重定向' }]
  ]) {
    for (const [key, label] of Object.entries(labels)) {
      const before = previous.value[section]?.[key], after = current.value[section]?.[key]
      if (before == null && after == null) continue
      const diff = after - before
      if (before === after && section === 'request_stats' && key !== 'total') continue
      rows.push({ label, before, after, delta: before == null || after == null ? '—' : diff > 0 ? '+' + diff : String(diff) })
    }
  }
  return rows
})
</script>

<style scoped>
.trial{background:#f6f9fc;border:1px solid #dbe5ef;padding:14px;border-radius:12px;margin:16px 0;line-height:1.55}
h3{font-size:16px;margin:0}
p,small{font-size:13px;color:#526981;display:block;margin:6px 0}
.attention{color:#92400e;background:#fff3db;border-radius:6px;padding:8px}
summary{cursor:pointer;font-weight:600;padding:10px 0}
details{border-top:1px solid #dbe5ef;margin-top:8px;font-size:14px}
dl,ul{margin:6px 0;padding:0}
dl div{display:grid;grid-template-columns:1fr 1fr 52px;gap:8px;padding:3px 0}
dd{margin:0;text-align:right;font-variant-numeric:tabular-nums}
.delta{color:#476685}
li{list-style:none;padding:4px 0}
li span{margin-right:6px}
code{color:#526981;overflow-wrap:anywhere}
.phone summary{padding:14px 0}
.phone code{display:block}
.phone dl div{padding:8px 0;border-bottom:1px solid #e6edf4}
</style>
