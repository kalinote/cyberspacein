<template>
  <div v-if="!mobile || !selected" class="line mb-4">
    <div class="tools"><el-button type="primary" @click="open()">新建运行</el-button><el-button @click="refresh">刷新</el-button></div>
    <small>调试记录保留 {{ data.days }} 天 · 输出预览上限 {{ Math.round(data.limit/1024) }} KiB</small>
  </div>
  <el-alert v-if="unavailable" title="此组件尚未启用独立运行。请在系统配置中登记组件 ID，并关联已启用的普通节点。" type="info" :closable="false" class="mb-4"/>
  <div v-if="mobile && selected && !run" class="panel">
    <el-button @click="selected=''">‹ 返回记录</el-button>
    <p class="my-4">{{ failed?'记录暂时不可用，请重试或返回列表':'正在加载运行详情…' }}</p>
    <el-button v-if="failed" @click="inspect(selected)">重试</el-button>
  </div>
  <div class="split">
    <div v-if="!mobile||!selected" class="panel">
      <el-tabs v-model="tab"><el-tab-pane v-for="v in ['运行历史','执行中','参数模板']" :key="v" :label="v" :name="v"/></el-tabs>
      <el-input v-model="q" clearable placeholder="按名称或组件 ID 筛选"/>
      <div class="scroll">
        <template v-if="tab==='运行历史'">
          <button v-for="r in history" :key="r._id" class="pick" :class="{chosen:r._id===selected}" @click="inspect(r._id)">
            <b>{{ title(r) }}</b><small>{{ r.mode==='debug'?'调试':'正式' }} · {{ status[r.status]||r.status }} · {{ new Date(r.created).toLocaleString() }}</small>
          </button>
          <el-empty v-if="!history.length" description="暂无独立运行记录"/>
        </template>
        <template v-if="tab==='执行中'">
          <section v-for="(runs,id) in running" :key="id" class="item">
            <b>{{ id }} · {{ runs.length }} 个实例</b>
            <div v-for="r in runs" :key="r._id" class="item">
              <small>{{ r._id }} · {{ status[r.status]||r.status }}</small>
              <button v-if="data.history.some(h=>h._id===r.action_id)" class="pick" @click="inspect(r.action_id)">管理独立实例 →</button>
              <router-link v-else :to="'/action/'+r.action_id">由所属行动控制 →</router-link>
            </div>
          </section>
          <el-empty v-if="!Object.keys(running).length" description="没有执行中的实例"/>
        </template>
        <template v-if="tab==='参数模板'">
          <div v-for="t in templates" :key="t._id" class="item">
            <b>{{ t.name }}</b><p class="hint">{{ title(t) }}</p>
            <el-button @click="open(t)">使用</el-button><el-button text type="danger" @click="remove(t)">删除</el-button>
          </div>
          <el-empty v-if="!templates.length" description="可在新建运行时保存模板"/>
        </template>
      </div>
    </div>
    <section v-if="selected&&run" class="panel stack">
      <el-button v-if="mobile" link @click="selected='';run=null">‹ 返回记录</el-button>
      <div class="line"><h2>{{ title(run) }}</h2><el-tag>{{ status[run.status]||run.status }}</el-tag></div>
      <small>{{ run._id }} · 限时 {{ run.timeout }} 秒</small>
      <div class="tools">
        <el-button @click="open(run)">复用参数</el-button>
        <el-button v-if="active" type="danger" plain @click="stop">停止此实例</el-button>
        <el-button v-if="run.output!=null" @click="download">下载输出</el-button>
      </div>
      <el-alert v-if="run.error" type="error" :title="run.error" :closable="false"/>
      <details><summary>参数及输入</summary><pre>{{ JSON.stringify({config:run.config,inputs:run.inputs},null,2) }}</pre></details>
      <h3>运行日志 · 最近 100 条</h3><pre>{{ run.logs?.join('\n')||'等待日志' }}</pre>
      <h3>输出</h3><pre>{{ JSON.stringify(run.output,null,2)||'暂无输出' }}</pre>
    </section>
    <section v-else-if="!mobile" class="panel">
      <h2>独立运行与隔离调试</h2>
      <p class="hint my-3">正式任务通过单节点行动派发，可按实例停止。调试仅执行本地纯值计算，不连接业务存储或队列。</p>
      <el-empty description="从左侧选择记录，或新建运行"/>
    </section>
  </div>
  <el-drawer class="sheet" v-model="drawer" :size="mobile?'100%':'580px'" title="配置运行" :close-on-click-modal="false">
    <div class="stack">
      <el-alert type="warning" :closable="false" title="配置、输入、日志和输出在工作区共享。请勿填写密钥或敏感资料。"/>
      <div v-if="mobile" class="phone-switch">
        <button :aria-pressed="!inputPage" @click="inputPage=false">1 · 组件参数</button>
        <button :aria-pressed="inputPage" :disabled="!current" @click="inputPage=true">2 · 输入与执行</button>
      </div>
      <div v-show="!mobile || !inputPage" class="stack">
      <label>组件与运行模式
        <el-select v-model="choice" @change="reset" filterable>
          <el-option v-for="(c,i) in data.choices" :key="c.id+c.node" :value="i" :label="(c.mode==='formal'?'正式 · ':'调试 · ')+c.name+' · '+c.id" />
        </el-select>
      </label>
      <template v-if="current">
        <label v-if="current.mode==='formal'">超时秒数<el-input-number v-model="timeout" :min="1" :max="86400"/></label>
        <InputRenderer v-for="f in current.inputs" :key="current.node+f.name" :input-config="f" v-model="config[f.name]" />
      </template>
      </div>
      <div v-if="current" v-show="!mobile || inputPage" class="stack">
        <p class="hint">输入对象的键对应端口。数组或 JSONL 会放入首个端口。{{ current.mode==='debug'?'调试使用输出字段作为键。':'端口：'+current.ports.join('、') }}</p>
        <input :class="mobile && 'min-h-11 file:rounded-lg file:bg-blue-50 file:p-3 file:text-blue-700'" aria-label="导入 JSON 文件" type="file" accept=".json,.jsonl" @change="file"/>
        <el-select v-model="reuse" placeholder="选取历史输出" @change="fromRun">
          <el-option v-for="h in data.history.filter(h=>h.status==='completed')" :key="h._id" :value="h._id" :label="title(h)+' · '+new Date(h.created).toLocaleString()"/>
        </el-select>
        <el-input type="textarea" :rows="7" v-model="input" aria-label="JSON 输入"/>
        <el-input v-model="templateName" placeholder="选填参数模板名称"/>
      </div>
    </div>
    <template #footer>
      <el-button v-if="mobile && !inputPage" type="primary" class="w-full" :disabled="!current" @click="inputPage=true">下一步 · 输入数据</el-button>
      <div v-else :class="{tools:mobile}"><el-button :loading="busy" :disabled="!templateName.trim()" @click="submit(true)">保存模板</el-button><el-button type="primary" :loading="busy" @click="submit(false)">{{current?.mode==='formal'?'正式执行':'开始调试'}}</el-button></div>
    </template>
  </el-drawer>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import InputRenderer from '@/components/action/nodes/components/InputRenderer.vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useMobileViewport } from '@/composables/useMobileViewport'
import { request } from '@/utils/request'
const {isMobile:mobile}=useMobileViewport()
const requested=useRoute().query.component||''
const data=ref({choices:[],history:[],templates:[],active:[],limit:0}),tab=ref('运行历史'),q=ref(requested)
const inputPage=ref(false),failed=ref(false)
const selected=ref(''),run=ref(null),drawer=ref(false),choice=ref(0),config=ref({}),timeout=ref(300)
const input=ref('{}'),reuse=ref(''),templateName=ref(''),busy=ref(false)
const status={created:'已创建',dispatched:'已派发',ready:'待启动',running:'运行中',completed:'完成',partially_completed:'部分完成',failed:'失败',cancelled:'取消',stopped:'停止',timeout:'超时',deleted:'已删除',paused:'暂停'}
const current=computed(()=>data.value.choices[choice.value])
const unavailable=computed(()=>requested&&data.value.choices.length&&!data.value.choices.some(c=>c.id===requested))
const title=r=>data.value.choices.find(c=>c.node===r.node&&c.id===r.component)?.name||r.component
const matches=r=>[r.component,title(r),r.name].join(' ').includes(q.value)
const history=computed(()=>data.value.history.filter(matches))
const templates=computed(()=>data.value.templates.filter(matches))
const running=computed(()=>data.value.active.filter(r=>r.component_id.includes(q.value)).reduce((map,r)=>{(map[r.component_id]??=[]).push(r);return map},Object.create(null)))
const active=computed(()=>run.value?.mode==='formal'&&['ready','running','paused'].includes(run.value.status))
let timer,seq=0
/** 刷新历史及当前任务，切换实例时丢弃先前响应。 */
async function inspect(id){
  const generation=++seq
  if(id!==selected.value){
    run.value=null
    if(mobile.value)window.scrollTo(0,0)
  }
  selected.value=id
  failed.value=false
  try{
    const res=await request.get('/studio/runs/'+id)
    if(generation===seq&&id===selected.value)run.value=res.data
  }catch{
    if(generation===seq)failed.value=true
  }
}
/** 轮询期间不重置正在编辑的参数。 */
async function refresh(){
  if(drawer.value)return
  const res=await request.get('/studio/components')
  if(!drawer.value)data.value=res.data
  if(selected.value&&active.value)await inspect(selected.value)
}
/** 切换组件时按节点声明重建表单。 */
function reset(){
  config.value=Object.fromEntries((current.value?.inputs||[]).filter(f=>f.default!=null).map(f=>[f.name,f.default]))
  input.value=current.value?.mode==='debug'?'{"items":["甲","乙"]}':'{}'
  reuse.value=''
  templateName.value=''
  timeout.value=300
}
/** 复制模板或历史参数，避免修改原记录。 */
function open(item){
  const i=data.value.choices.findIndex(c=>item?c.id===item.component&&c.node===item.node:c.id===requested)
  if(item&&i<0)return ElMessage.warning('该组件已停用')
  choice.value=Math.max(i,0)
  reset()
  if(item){
    config.value={...item.config}
    input.value=JSON.stringify(item.inputs,null,2)
    templateName.value=item.name||''
    timeout.value=item.timeout
  }
  inputPage.value=false
  drawer.value=true
}
/** 文件在本地解析，只提交结构化值。 */
async function file(event){
  const f=event.target.files[0]
  if(!f)return
  if(f.size>1048576)return ElMessage.warning('文件不得超过 1 MiB')
  try{
    const raw=await f.text()
    input.value=JSON.stringify(f.name.toLowerCase().endsWith('.jsonl')?raw.split(/\r?\n/).filter(s=>s.trim()).map(s=>JSON.parse(s)):JSON.parse(raw),null,2)
  }catch{ElMessage.error('请检查 JSON 或 JSONL 格式')}
}
/** 仅允许复用完整的历史输出。 */
async function fromRun(id){
  const {data:r}=await request.get('/studio/runs/'+id)
  if(r.output==null||r.output.已截断)return ElMessage.warning('没有可复用的完整输出')
  input.value=JSON.stringify(r.output,null,2)
}
/** 统一提交模板、调试和正式运行。 */
async function submit(template){
  const c=current.value
  if(!c||busy.value)return
  let inputs
  try{inputs=JSON.parse(input.value)}catch{return ElMessage.error('输入不是有效的 JSON')}
  if(Array.isArray(inputs))inputs={[c.ports[0]||config.value.field||'items']:inputs}
  if(!inputs||typeof inputs!=='object')return ElMessage.warning('请输入对象或数组')
  if(c.inputs.some(f=>f.required&&[null,undefined,''].includes(config.value[f.name]))) {
    inputPage.value=false
    return ElMessage.warning('请填写必填参数')
  }
  if(!template&&c.mode==='formal'&&!await ElMessageBox.confirm('正式执行可能读写业务数据，确定派发？','正式执行').then(()=>true,()=>false))return
  busy.value=true
  try{
    const body={component:c.id,node:c.node,mode:c.mode,timeout:timeout.value,config:config.value,inputs}
    const res=await request.post(template?'/studio/templates':'/studio/runs',template?{...body,name:templateName.value.trim()}:body)
    drawer.value=false
    if(template&&mobile.value){selected.value='';run.value=null}
    tab.value=template?'参数模板':'运行历史'
    q.value=''
    await refresh()
    if(!template)await inspect(res.data)
    else ElMessage.success('模板已保存')
  }finally{busy.value=false}
}
/** 删除共享模板前确认名称。 */
async function remove(t){
  if(!await ElMessageBox.confirm('删除模板 '+t.name+'？').then(()=>true,()=>false))return
  await request.post('/studio/templates',{...t,remove:true})
  await refresh()
}
/** 只停止确认时选中的实例。 */
async function stop(){
  const id=selected.value
  if(!await ElMessageBox.confirm('确定停止此独立实例？').then(()=>true,()=>false))return
  await request.post('/studio/runs/'+id+'/stop')
  await refresh()
}
/** 导出当前记录的受限输出。 */
function download(){
  const a=document.createElement('a')
  a.href=URL.createObjectURL(new Blob([JSON.stringify(run.value.output)],{type:'application/json'}))
  a.download=selected.value+'.json'
  a.click()
  setTimeout(()=>URL.revokeObjectURL(a.href),1000)
}
onMounted(()=>{refresh();timer=setInterval(()=>{if(!document.hidden)refresh()},5000)})
onBeforeUnmount(()=>clearInterval(timer))
</script>
