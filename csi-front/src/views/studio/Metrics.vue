<template>
  <section v-if="resources && mobile" class="panel stack">
    <div class="line">
      <h2>活跃进程 · {{ processes.length }}</h2>
      <el-button :loading="busy" @click="load">刷新</el-button>
    </div>
    <div class="phone-switch" aria-label="按占用从高到低排序">
      <button v-for="(title,key) in {percent:'CPU 优先',rss:'内存优先'}" :key="key"
        :aria-pressed="order === key" @click="order = key">{{ title }}</button>
    </div>
    <p class="hint">近两分钟活跃 · 每 10 秒刷新 · 点按进程查看采样</p>
    <button v-for="p in sorted" :key="p._id" class="process-row" @click="processId=p._id">
      <span class="line"><b>{{ p._id }}</b><span aria-hidden="true">›</span></span>
      <span class="line"><span>CPU {{ p.percent == null ? '采样中' : p.percent + '%' }}</span>
        <span>{{ (p.rss/1048576).toFixed(1) }} MiB</span></span>
      <div class="track"><i :style="{width:Math.min(100,100*(p[order]||0)/(sorted[0][order]||1))+'%'}"></i></div>
    </button>
    <small v-if="sorted.length">条形长度相对于当前最高{{ order==='rss'?'内存':' CPU' }}占用。</small>
    <el-empty v-else :image-size="70" description="等待进程采样" />
    <MobileSheet :model-value="!!processId" @update:model-value="processId=''" title="进程采样">
      <dl v-if="sample" class="grid gap-4 wrap-anywhere">
        <dt class="text-slate-500">进程标识</dt><dd>{{ sample._id }}</dd>
        <div class="flex justify-between"><dt>CPU（按单核）</dt><dd>{{ sample.percent == null ? '等待下一次采样' : sample.percent+'%' }}</dd></div>
        <div class="flex justify-between"><dt>常驻内存</dt><dd>{{ (sample.rss/1048576).toFixed(1) }} MiB</dd></div>
        <div class="flex justify-between"><dt>采样时间</dt><dd>{{ new Date(sample.at).toLocaleString() }}</dd></div>
      </dl>
      <p v-else>该进程已不在活跃列表中</p>
      <template #footer><el-button class="w-full" @click="processId=''">返回进程列表</el-button></template>
    </MobileSheet>
  </section>
  <section v-else-if="resources" class="panel">
    <div class="line"><h2>进程资源</h2><el-button @click="load">刷新</el-button></div>
    <p class="hint my-3">显示最近两分钟活跃的 API 和分析 Worker。CPU 按单核计算，首次采样暂无占用率。</p>
    <article v-for="p in processes" :key="p._id" class="item">
      <b>{{ p._id }}</b>
      <div class="line"><span>CPU {{ p.percent==null?'—':p.percent+'%' }}</span><span>常驻内存 {{ p.rss==null?'—':(p.rss/1048576).toFixed(1)+' MiB' }}</span><small>{{ new Date(p.at).toLocaleString() }}</small></div>
      <div class="track"><i :style="{width:Math.min(100,p.percent||0)+'%'}"></i></div>
    </article>
    <el-empty v-if="!processes.length" description="等待采样" />
  </section>
  <template v-else>
    <section v-if="mobile" class="panel stack">
      <div class="line"><b>{{ period }} · {{ source }}</b><el-button :loading="busy" @click="load">刷新</el-button></div>
      <small v-if="workspace">{{ workspace }}</small>
      <div class="pair">
        <el-button type="primary" plain @click="filters={period,workspace,source,start:from?local(from).slice(0,16):'',end:to?local(to).slice(0,16):''};filterOpen=true">时间与筛选</el-button>
        <el-button v-if="canManagePrices" @click="settings=true">价格与标签</el-button>
      </div>
      <MobileSheet v-model="filterOpen" title="统计范围">
        <div class="grid gap-3">
          <label>时间范围<select class="phone-field" v-model="filters.period"><option v-for="v in ['最近24小时','最近7天','最近30天','本日','本周','本月','自定义']" :key="v">{{ v }}</option></select></label>
          <template v-if="filters.period==='自定义'">
            <label>开始<input class="phone-field" type="datetime-local" v-model="filters.start" /></label>
            <label>结束<input class="phone-field" type="datetime-local" v-model="filters.end" /></label>
          </template>
          <label>工作区<select class="phone-field" v-model="filters.workspace"><option value="">所有工作区</option><option v-for="w in spaces" :key="w">{{ w }}</option></select></label>
          <label>来源<select class="phone-field" v-model="filters.source"><option v-for="v in ['全部来源','手动','行动','实体','情报目标','告警','报告写入','来源未核实','子 Agent']" :key="v">{{ v }}</option></select></label>
        </div>
        <template #footer><el-button type="primary" class="w-full" @click="applyFilters">应用筛选</el-button></template>
      </MobileSheet>
    </section>
    <section v-else class="panel stack">
      <div class="tools">
        <el-select v-model="period" @change="load"><el-option v-for="v in ['最近24小时','最近7天','最近30天','本日','本周','本月','自定义']" :key="v" :value="v"/></el-select>
        <el-select v-model="workspace" clearable placeholder="所有工作区"><el-option v-for="w in spaces" :key="w" :value="w"/></el-select>
        <el-select v-model="source"><el-option v-for="v in ['全部来源','手动','行动','实体','情报目标','告警','报告写入','来源未核实','子 Agent']" :key="v" :value="v"/></el-select>
        <el-button :loading="busy" @click="load">刷新</el-button>
        <el-button v-if="canManagePrices" @click="settings=true">价格与标签</el-button>
      </div>
      <div v-if="period==='自定义'" class="tools"><el-date-picker v-model="from" type="datetime" placeholder="起始时间"/><el-date-picker v-model="to" type="datetime" placeholder="结束时间"/><el-button @click="load">应用</el-button></div>
      <p class="hint">按运行创建时间统计。完成率以终态运行为分母，达成率只统计有明确业务结果的终态运行。执行耗时扣除已记录的挂起等待。旧子任务按父运行计数。</p>
    </section>
    <el-alert v-if="data.queue?.offline" type="error" show-icon :closable="false"
      :title="`分析执行端无心跳，仍有 ${data.queue.queued} 个任务排队`"
      :description="`最长已等待 ${data.queue.oldest_seconds} 秒。请检查分析 Worker 的健康状态，无需重新提交任务。`" />
    <section class="panel stack" aria-label="分析结果">
      <div class="line"><h2>分析结果</h2><span>区间内发布 {{ data.published ?? '—' }} 版报告</span></div>
      <small>发布量按发布时间统计全部可见工作区，独立于运行筛选。以下分类遵循上方筛选。</small>
      <div v-for="item in modes" :key="item.key" class="item">
        <b>{{ item.label }} · {{ item.runs }} 次运行</b>
        <div class="tools text-sm">
          <span>完成 {{ item.success }}（{{ item.done }}/{{ item.ended }}）</span>
          <span>达成 {{ item.achievement }}（{{ item.achieved }}/{{ item.assessed }}）</span>
          <span>待核对 {{ item.needsReview }}</span>
          <span>待审批 {{ item.awaiting }}</span>
          <span>计费不完整 {{ item.unmetered }}</span>
        </div>
      </div>
    </section>
    <div class="kpis">
      <div v-for="(label,key) in shownLabels" :key="key"><small>{{ label }}</small><strong>{{ summary[key] }}</strong></div>
    </div>
    <button v-if="mobile" class="w-full min-h-11 text-blue-700" @click="expanded=!expanded" :aria-expanded="expanded">{{ expanded?'收起指标':'查看全部指标' }}</button>
    <p class="hint mb-4">费用按当前人民币单价估算。未定价 {{ summary.unknown }} 次，缺失用量 {{ summary.missing }} 次。历史未采集的调用不计费用，非流式响应不计首字。</p>
    <section class="panel">
      <div class="line"><h2>用量与趋势</h2><el-select v-model="dimension" style="width:145px"><el-option v-for="(v,k) in dimensions" :key="k" :value="k" :label="v"/></el-select></div>
      <small v-if="dimension==='tags'||dimension==='model'">同一运行可能出现在多个分组，运行数请以上方汇总为准。</small>
      <template v-if="mobile">
        <details v-for="g in groups" :key="g.key" class="item"><summary>{{ g.label }} · {{ g.runs }} 次 · {{ g.success }}</summary><div class="pair mt-3"><span v-for="(v,k) in labels" :key="k">{{ v }} {{ g[k] }}</span></div></details>
      </template>
      <el-table v-else :data="groups" max-height="450"><el-table-column prop="label" :label="dimensions[dimension]" fixed width="165"/><el-table-column v-for="(v,k) in labels" :key="k" :prop="k" :label="v" min-width="120" sortable/></el-table>
    </section>
    <section class="panel">
      <el-tabs v-model="list"><el-tab-pane v-for="v in ['实时任务','失败原因','运行明细']" :key="v" :name="v" :label="v"/></el-tabs>
      <div class="scroll">
        <details v-for="r in visible" :key="r._id" class="item">
          <summary>{{ r.agent }} · {{ status[r.status]||r.status }} · {{ r.source }} · {{ new Date(r.created_at).toLocaleString() }}</summary>
          <p class="hint">{{ modeLabels[r.mode] || '历史记录' }} · {{ r.model }}（{{ r.model_inferred ? '当前映射推断' : '运行快照' }}） · {{ taskOutcomes[r.task_outcome] || '未评定' }}</p>
          <router-link v-if="r.task_id" class="mr-3" :to="taskLink(r.task_id)">打开调查</router-link>
          <router-link v-if="r.session_id" :to="'/agent/analysis/'+r.session_id">打开会话</router-link>
          <router-link v-else :to="'/action/'+r.action_id">打开行动</router-link> · {{ r._id }}
          <p v-if="r.error">{{ r.error }}</p>
          <div v-for="g in r.groups" :key="g._id.model+g._id.child" class="hint">{{ g._id.model }} · {{ g._id.child||'主任务' }} · {{ g.calls }} 次调用 · {{ g.input+g.output }} Token</div>
        </details>
        <el-empty v-if="!visible.length" description="该范围内没有相应任务" />
      </div>
    </section>
    <el-drawer v-model="settings" class="sheet" title="价格与业务标签" :size="mobile?'100%':'480px'">
      <div class="stack">
        <h2>人民币 / 百万 Token</h2>
        <el-select v-model="model" filterable placeholder="选择模型" @change="price={input:0,output:0,cached:0,...data.config['price:'+model]}"><el-option v-for="m in models" :key="m" :value="m"/></el-select>
        <label v-for="(label,k) in {input:'普通输入',output:'输出',cached:'缓存命中'}" :key="k">{{ label }}<el-input-number v-model="price[k]" :min="0" :max="10000000"/></label>
        <el-button :disabled="!model" @click="save({kind:'price',key:model,input:price.input,output:price.output,cached:price.cached})">保存价格</el-button>
        <h2>引擎标签</h2>
        <el-select v-model="agent" placeholder="选择分析引擎" @change="tags=[...(data.config['tags:'+agent]?.tags||[])]"><el-option v-for="(a,k) in data.agents" :key="k" :label="a.name" :value="k"/></el-select>
        <el-select v-model="tags" filterable allow-create default-first-option multiple placeholder="按回车添加业务标签"/>
        <el-button :disabled="!agent" @click="save({kind:'tags',key:agent,tags})">保存标签</el-button>
      </div>
    </el-drawer>
  </template>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { ElMessage } from 'element-plus'
import { request } from '@/utils/request'
import { hasPerm } from '@/utils/permissionKit'
import { PERM } from '@/utils/permissions'
import { useMobileViewport } from '@/composables/useMobileViewport'
import MobileSheet from '@/components/mobile/MobileSheet.vue'
import { taskLink, taskOutcomes } from '@/utils/agent/investigation'
import { summarize, groupRuns } from './metrics'
const props=defineProps({resources:Boolean})
const canManagePrices=computed(()=>hasPerm(PERM.operations.agent.pricing.update))
const {isMobile:mobile}=useMobileViewport()
const data=ref({runs:[],models:[],agents:{},config:{}}),processes=ref([]),busy=ref(false)
const workspace=ref(''),source=ref('全部来源'),period=ref('最近7天'),from=ref(),to=ref(),dimension=ref('agent'),list=ref('实时任务')
const settings=ref(false),model=ref(''),agent=ref(''),price=ref({}),tags=ref([])
const dimensions={agent:'分析引擎',model:'底层模型',tags:'业务标签',date:'每日趋势',source:'触发来源'}
const labels={runs:'运行',sessions:'会话',children:'子任务',queued:'排队中',running:'运行中',success:'运行完成率',achievement:'任务达成率',needsReview:'待核对',avg:'平均执行耗时',wait:'平均排队',first:'平均首字',p95:'P95 耗时',calls:'模型调用',tools:'工具请求',input:'输入 Token',output:'输出 Token',cached:'缓存命中',cost:'估算费用（元）'}
const filterOpen=ref(false), filters=ref({}), expanded=ref(false)
const order=ref('percent'), processId=ref('')
const sorted=computed(()=>[...processes.value].sort((a,b)=>(b[order.value]??-1)-(a[order.value]??-1)))
const sample=computed(()=>processes.value.find(p=>p._id===processId.value))
const shownLabels=computed(()=>mobile.value&&!expanded.value
  ? {runs:labels.runs,success:labels.success,calls:labels.calls,cost:labels.cost} : labels)

/** 同时应用手机筛选项，取消面板时保留当前统计范围。 */
function applyFilters(){
  const draft=filters.value
  if(draft.period==='自定义'){
    if(!draft.start || !draft.end || draft.start>=draft.end)return ElMessage.warning('结束时间必须晚于开始时间')
    from.value=new Date(draft.start)
    to.value=new Date(draft.end)
  }
  period.value=draft.period
  source.value=draft.source
  workspace.value=draft.workspace
  filterOpen.value=false
  load()
}
const status={queued:'排队中',running:'运行中',completed:'已完成',failed:'失败',paused:'暂停',cancelled:'已取消',interrupted:'已中断',awaiting_approval:'待审批'}
const models=computed(()=>[...new Set([...data.value.models,...data.value.runs.flatMap(r=>r.groups.map(g=>g._id.model))])])
const spaces=computed(()=>[...new Set(data.value.runs.map(r=>r.workspace_id))])
const rows=computed(()=>{
  const runs=data.value.runs.filter(r=>!workspace.value||r.workspace_id===workspace.value)
  if(source.value==='子 Agent')return runs.map(r=>({...r,source:'子 Agent',groups:r.groups.filter(g=>g._id.child)})).filter(r=>r.groups.length)
  return runs.filter(r=>source.value==='全部来源'||r.source===source.value)
})
const visible=computed(()=>rows.value.filter(r=>list.value==='实时任务'?!r.finished_at:list.value==='失败原因'?['failed','interrupted'].includes(r.status):true))
const modeLabels={qa:'会话问答',formal:'正式调查',native:'固定内容分析',transfer:'知识变更'}
const modes=computed(()=>Object.entries(modeLabels).map(([key,label])=>({
  key,label,...summarize(rows.value.filter(row=>(row.mode||'qa')===key),data.value.config),
})))
const summary=computed(()=>summarize(rows.value,data.value.config))
const groups=computed(()=>groupRuns(rows.value,dimension.value,data.value.config))
const local=d=>new Date(d.getTime()-d.getTimezoneOffset()*60000).toISOString().slice(0,-1)
let timer,seq=0
/** 按当前区间刷新，旧请求不能覆盖新筛选。 */
async function load(){
  const id=++seq
  let end=new Date(),start=new Date()
  const p=period.value
  if(p==='自定义'){
    if(!from.value||!to.value||from.value>=to.value){busy.value=false;return}
    start=from.value
    end=to.value
  }else if(p.startsWith('最近'))start=new Date(+end-86400000*({'最近24小时':1,'最近7天':7,'最近30天':30}[p]))
  else{
    start.setHours(0,0,0,0)
    if(p==='本周')start.setDate(start.getDate()-(start.getDay()+6)%7)
    if(p==='本月')start.setDate(1)
  }
  busy.value=true
  try{
    const res=props.resources?await request.get('/studio/resources'):await request.get('/studio/metrics',{start:local(start),end:local(end)})
    if(id!==seq)return
    if(props.resources)processes.value=res.data
    else data.value=res.data
  }finally{if(id===seq)busy.value=false}
}
/** 提交计价或标签设置后重新统计。 */
async function save(body){
  await request.post('/studio/pricing',body)
  ElMessage.success('配置已保存')
  await load()
}
onMounted(()=>{load();timer=setInterval(()=>{if(!busy.value&&!document.hidden&&!settings.value)load()},props.resources?10000:30000)})
onBeforeUnmount(()=>clearInterval(timer))
</script>
