<template>
  <section class="maintenance">
    <header><div><h2>目录维护</h2><small>仅统计已登记的历史对象，个人文件区单独计量。</small></div>
      <el-button icon="Refresh" :loading="busy" @click="reload">刷新</el-button>
    </header>
    <p v-if="failed" role="alert">暂时无法读取维护信息，请稍后重试。</p>
    <template v-if="data">
      <div class="metrics">
        <div><span>已登记对象</span><b>{{ total.count.toLocaleString() }}</b></div>
        <div><span>已登记大小</span><b>{{ formatBytes(total.bytes) }}</b></div>
        <div><span>确认缺失</span><b>{{ data.signals.missing }}</b></div>
        <div><span>损坏或隔离</span><b>{{ data.signals.blocked }}</b></div>
      </div>
      <p v-if="data.signals.stalled || data.signals.failed" class="notice">
        {{ data.signals.stalled }} 个执行租约逾期，{{ data.signals.failed }} 个任务失败。请核实执行器和存储权限。
      </p>
      <section v-if="data.verification" class="checks">
        <p v-if="data.private_media">私有采集文件最近一次盘点共 {{ data.private_media.objects }} 个，{{ formatBytes(data.private_media.bytes) }}。有效引用 {{ data.private_media.links }} 处，未关联 {{ data.private_media.unassigned }} 个，未登记 {{ data.private_media.unregistered }} 个。</p>
        <p>已核对对象头 {{ ((data.verification.metadata_checked?.count || 0) + (data.verification.verified?.count || 0)).toLocaleString() }} 个，其中完整校验 {{ (data.verification.verified?.count || 0).toLocaleString() }} 个（{{ formatBytes(data.verification.verified?.bytes || 0) }}）。</p>
        <p v-if="data.signals.missing_links" class="notice">另有 {{ data.signals.missing_links }} 个有效归档位置已确认找不到原件。</p>
        <details v-if="data.completed_scopes?.length">
          <summary>查看各分区最近一次完整扫描</summary>
          <p class="explain">受管位置仅计算已归档的引用。候选重复与完整校验重复可能重叠，未归属对象及重复对象均保留原件。</p>
          <div v-for="part in data.completed_scopes" :key="part.id" class="scope">
            <strong>{{ scopes[part.prefix || part.scope] || part.prefix || part.scope }}</strong>
            <span>{{ actions[part.command] }} {{ (part.counters.scanned || 0).toLocaleString() }} 条</span>
            <span v-if="part.command === 'references'">
              {{ part.counters.archived ? '受管位置已关联 ' + (part.counters.matched || 0).toLocaleString() + ' / ' + part.counters.archived.toLocaleString() : '无受管位置' }}
              <small v-if="part.counters.external"> · 外链 {{ part.counters.external.toLocaleString() }}</small>
              <small v-if="part.counters.unresolved"> · 待核对 {{ part.counters.unresolved.toLocaleString() }}</small>
            </span>
            <span v-else-if="part.command === 'reconcile' && part.prefix">
              未归属 {{ (part.counters.unassigned_candidate || 0).toLocaleString() }} 个
              <small>· 候选 {{ part.counters.duplicate_groups_sha256_candidate || 0 }} 组 · 已验证重复 {{ part.counters.duplicate_groups_sha256 || 0 }} 组</small>
            </span>
            <span v-else-if="part.command === 'reconcile'">对象可用 {{ (part.counters.archive_available || 0).toLocaleString() }} 个位置</span>
            <span v-else-if="part.command === 'verify'">{{ part.tier === 'sha256' ? '逐字节校验' : '核对对象头' }}</span>
            <span v-else>{{ formatBytes(part.counters.bytes || 0) }}</span>
            <small>{{ fileTime(part.updated_at) }}</small>
          </div>
        </details>
        <details>
          <summary>回执、告警与读路径</summary>
          <dl><div v-for="(label, key) in signals" :key="key"><dt>{{ label }}</dt><dd :class="{ notice: data.signals[key] }">{{ data.signals[key] ?? '—' }}</dd></div></dl>
          <p v-if="!data.recent_reads?.length" class="explain">近期没有启用批量解析的详情访问记录。</p>
          <div v-for="row in data.recent_reads" :key="row.scope + row.mode + row.updated_at" class="scope">
            <strong>{{ scopes[row.scope] || row.scope }}</strong>
            <span>{{ row.mode === 'managed' ? '受控读取' : '旁路比对' }} · {{ row.pages }} 页</span>
            <span>可预览 {{ row.previewable }} / {{ row.positions }} · 受限 {{ row.blocked }}</span>
            <small>{{ fileTime(row.updated_at) }}</small>
          </div>
        </details>
      </section>
      <header><h3>最近任务</h3><small>{{ fileTime(data.at) }} 更新</small></header>
      <p v-if="!data.jobs.length">还没有执行记录。先用管理命令盘点需要接入的来源。</p>
      <article v-for="job in data.jobs" :key="job.id">
        <button class="job" type="button" @click="expand(job)" :aria-expanded="selected?.id === job.id">
          <strong>{{ actions[job.command] }} · {{ scopes[job.prefix || job.scope] || job.prefix || job.scope || '指定批次' }}
            <small v-if="job.selection !== 'scope'">{{ job.selection === 'window' ? '时间窗' : '指定记录' }}</small></strong>
          <span :class="job.status">{{ states[job.status] }}</span>
          <span>
            已扫 {{ (job.counters.scanned || 0).toLocaleString() }}
            <template v-if="job.total_records != null"> / {{ job.total_kind === 'estimate' ? '约 ' : '' }}{{ job.total_records.toLocaleString() }}</template>
            <small v-else> · 上限 {{ job.limit.toLocaleString() }}</small>
          </span>
          <small>{{ fileTime(job.updated_at) }}</small>
          <el-icon><component :is="selected?.id === job.id ? 'ArrowUp' : 'ArrowDown'" /></el-icon>
        </button>
        <div class="inspector" v-if="job.id === selected?.id">
          <code>{{ selected.id }}</code>
          <p>计划上限 {{ selected.limit.toLocaleString() }} 条 · 已提交 {{ selected.pages }} 页 · 规则 {{ selected.rule }}</p>
          <p v-if="selected.total_records != null">{{ bases[selected.total_kind] }} {{ selected.total_records.toLocaleString() }} 条</p>
          <p v-if="selected.requested">已申请{{ operations[selected.requested] }}，等待当前页完成。</p>
          <p v-if="selected.status === 'queued'">等待管理命令领取。本页不会直接启动扫描。</p>
          <p v-if="selected.status === 'partial'">达到本次上限，数据尚未全部覆盖。</p>
          <p v-if="selected.error">{{ reasons[selected.error] || '异常代码' }} · {{ selected.error }}</p>
          <p v-if="selected.heartbeat_at">最近心跳 {{ fileTime(selected.heartbeat_at) }}</p>
          <dl><template v-for="(n, name) in selected.counters" :key="name">
            <div v-if="n && (!name.startsWith('reason_') || !selected.counters[name.slice(7)])"><dt>{{ counts[name] || reasons[name.slice(7)] || reasons[name] || name }}</dt><dd>{{ name.includes('bytes') ? formatBytes(n) : n }}</dd></div>
          </template></dl>
          <details v-if="selected.samples?.length"><summary>待核对样本</summary>
            <p v-for="s in selected.samples" :key="s.subject + s.error">{{ reasons[s.error] || s.error }} · {{ s.subject }}</p></details>
          <footer v-if="canControl">
            <el-button v-for="a in options(job)" :key="a" :disabled="busy" @click="operate(job, a)">{{ operations[a] }}</el-button>
          </footer>
        </div>
      </article>
    </template>
  </section>
</template>
<script setup>
import { ref, computed, onMounted } from 'vue'
import { ElMessageBox } from 'element-plus'
import { fileApi } from '@/api/files'
import { archiveLabels, fileLabels, sourceKinds, formatBytes, fileTime } from '@/utils/files'

defineProps({ canControl: Boolean })
const actions = { inventory: '对象盘点', references: '引用回填', reconcile: '对账', verify: '核验', repair: '修复', 'revert-catalog': '撤回' }
const operations = { pause: '暂停', resume: '继续', retry: '重试', repeat: '按原计划重跑', cancel: '取消任务' }
const states = { queued: '等待执行', paused: '已暂停', succeeded: '完成', partial: '部分完成', running: '执行中', failed: '失败', cancelled: '已取消' }
const scopes = { ...sourceKinds, edit: '人工修订', wiki_revision: 'Wiki 历史修订', user: '外部用户', analysis_artifact: '分析附件',
  references: '引用', objects: '对象', 'logo/': '标识图', 'content_resource/': '内容资源', 'snapshots/': '快照', 'media_resource/': '贴文媒体' }
const signals = { pending: '待确认回执', pending_seconds: '最长等待秒数', unresolved_intents: '逾期上传意图',
  conflicts: '近一小时冲突或归档失败', recovery_failed: '补偿待核对', queued_seconds: '排队秒数', failed: '未恢复任务', stalled: '逾期租约' }
const bases = { observed: '本次遍历总量', estimate: '来源估计总量', snapshot: '所选范围快照总量' }
const reasons = { ...archiveLabels, ...fileLabels, object_limit: '达到单批上限', plan_changed: '计划身份变化，须重新盘点',
  missing_location: '缺少资源地址', invalid_record: '来源字段异常', locator_conflict: '地址与键冲突', source_changed: '来源已变动',
  field_absent: '缺少先前存在的字段', not_in_inventory: '尚未登记对象', source_missing: '找不到原记录', digest_mismatch: '摘要冲突', size_mismatch: '长度冲突',
  unsupported_location: '无法识别地址', inline_data: '内联数据', invalid_inline_data: '无效内联数据', object_changed: '对象已变化',
  object_blocked: '对象已隔离', missing_suspected: '疑似缺失', cannot_confirm: '暂无法确认', version_mismatch: '版本不符',
  duplicate_sha256: '经验证摘要重复', duplicate_sha256_candidate: '候选摘要重复',
  source_hidden_or_changed: '来源已覆盖、删除或变更', unassigned_candidate: '疑似未归属', archive_unconfirmed: '待核对引用' }
const counts = { scanned: '扫描量', with_media: '含媒体', no_media: '无媒体', slots: '引用位置', matched: '已关联', failed: '归档失败',
  verified: '通过校验', bytes: '对象大小', objects: '对象', published: '已发布', folded: '合并镜像', unchanged: '无变化', missing: '确认缺失',
  metadata_checked: '已核对对象头', inactive: '非当前引用', directory: '目录占位', archive_available: '对象可用', archive_missing: '引用已缺失',
  corrected: '原路径经验证修正', archive_version_mismatch: '对象版本不符', archive_digest_mismatch: '引用摘要不符',
  duplicate_bytes_sha256: '已验证的重复字节', duplicate_bytes_sha256_candidate: '疑似重复字节',
  duplicate_objects_sha256: '已验证重复组涉及对象', duplicate_objects_sha256_candidate: '候选组涉及对象', unassigned_bytes: '疑似未归属字节',
  duplicate_groups_sha256: '重复摘要组', duplicate_groups_sha256_candidate: '疑似重复组', blocked: '禁止核验', over_budget: '超出字节预算',
  restarted: '分区重扫', resolved_records: '问题已解决', superseded: '来源变更未发布', preserved: '保留后来发布', withdrawn: '已撤回',
  links: '有效引用', available: '可用', archived: '归档位置', external: '外部链接' }
const data = ref(null)
const selected = ref(null)
const failed = ref(false)
const busy = ref(false)
const total = computed(() => Object.values(data.value.objects).reduce((sum, obj) =>
  ({ count: sum.count + obj.count, bytes: sum.bytes + obj.bytes }), { count: 0, bytes: 0 }))

/** """只向已有计划提供服务端允许的动作。""" */
function options(job) {
  if (job.requested) return []
  if (['queued', 'running'].includes(job.status)) return ['pause', 'cancel']
  if (job.status === 'paused') return ['resume', 'cancel']
  if (job.status === 'failed' && job.error !== 'plan_changed') return ['retry']
  return job.status === 'succeeded' && ['inventory', 'references', 'reconcile'].includes(job.command) ? ['repeat'] : []
}

/** """刷新技术概况并清除过期进度。""" */
async function reload() {
  busy.value = true
  failed.value = false
  selected.value = null
  try { data.value = (await fileApi.summary()).data }
  catch { failed.value = true; data.value = null }
  finally { busy.value = false }
}

/** """仅在展开时取脱敏样本。""" */
async function expand(job) {
  if (selected.value?.id === job.id) selected.value = null
  else selected.value = (await fileApi.job(job.id)).data
}

/** """核对动作、范围和预算后再发送控制命令。""" */
async function operate(job, action) {
  try {
    await ElMessageBox.confirm('确认对“' + (scopes[job.scope] || job.scope || job.id) + '”执行' + operations[action] + '？单批上限 ' + job.limit + ' 条。', '文件任务')
  } catch { return }
  busy.value = true
  try {
    if (action === 'repeat') await fileApi.repeat(job)
    else await fileApi.control(job.id, action)
    await reload()
  } finally { busy.value = false }
}

onMounted(reload)
</script>
<style scoped>
.maintenance { margin: 0 auto; max-width: 1060px; font-size: 14px; color: #334155; padding-block: 8px 20px; }
header { display: flex; justify-content: space-between; align-items: center; padding-block: 16px; gap: 10px; }
h2,h3 { color: #162842; font-size: 16px; font-weight: 600; }
small,dt { color: #64748b; font-size: 12px; }
 .checks { padding: 14px 16px; background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; line-height: 1.65; }
.scope { display: grid; grid-template-columns: 1fr 1.4fr 2.7fr 160px; gap: 8px; padding-block: 10px; border-bottom: 1px solid #eef2f7; overflow-wrap: anywhere; }
.explain { margin-block: 8px; color: #64748b; font-size: 13px; }
.metrics { display: grid; grid-template-columns: repeat(4,minmax(0,1fr)); gap: 12px; margin-bottom: 12px; }
.metrics div { border: 1px solid #e2e8f0; background: white; border-radius: 10px; padding: 16px; }
.metrics span { color: #64748b; font-size: 13px; }
.metrics b { display: block; margin-top: 5px; color: #1e3b64; font-size: 22px; }
article { border-bottom: 1px solid #e7edf4; padding: 0 16px; background: white; }
.job { display: grid; align-items: center; gap: 8px; width: 100%; grid-template-columns: 1.3fr 90px 1fr 160px 20px; font-size: 13px; padding: 16px 0; cursor: pointer; text-align: left; overflow-wrap: anywhere; }
.inspector p { margin-top: 5px; }
.inspector { background: #f7f9fc; padding: 16px; font-size: 13px; overflow-wrap: anywhere; }
dl,footer { display: flex; flex-wrap: wrap; gap: 14px; padding-top: 12px; }
details { margin-top: 14px; }
summary { cursor: pointer; color: #2563eb; }
.succeeded { color: #047857; }
.failed,.notice { color: #b45309; }
@media(max-width:767px) {
  .checks { padding: 12px; }
  .scope { grid-template-columns: 1fr auto; gap: 4px; }
  .scope span:nth-of-type(2), .scope small { grid-column: 1 / -1; }
  .checks summary { min-height: 38px; padding-block: 6px; }
  .metrics,.job { grid-template-columns: repeat(2,minmax(0,1fr)); gap: 8px; }
  .metrics div,article { padding-inline: 10px; }
  .job span:first-of-type,.job small { text-align: right; }
  .job i { display: none; }
  footer :deep(button) { min-height: 42px; }
}
</style>
