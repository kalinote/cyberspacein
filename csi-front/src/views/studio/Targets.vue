<template>
  <div v-if="!mobile" class="line">
    <div class="tools"><router-link to="/search">检索</router-link><router-link to="/target/highlights">重点实体</router-link><router-link to="/target/wiki">专题 Wiki</router-link><router-link to="/evidence/chains">证据链</router-link></div>
    <el-button type="primary" @click="edit()">新建目标</el-button>
  </div>
  <template v-if="!mobile || !detail">
    <section class="kpis target-totals">
      <div v-for="(n,label) in overview" :key="label"><small>{{ label }}</small><strong>{{ n }}</strong></div>
    </section>
    <nav v-if="mobile" class="phone-tabs" aria-label="目标管理">
      <button v-for="v in ['目标列表','关系图谱','待确认','类型配置','回收站']" :key="v" :aria-pressed="tab===v" @click="tab=v">{{ v }}</button>
      <button class="create" @click="edit()">＋ 新建目标</button>
    </nav>
    <el-tabs v-else v-model="tab">
      <el-tab-pane v-for="label in ['目标列表','关系图谱','待确认','类型配置','回收站']" :key="label" :label="label" :name="label" />
    </el-tabs>
  </template>
  <section v-if="tab==='目标列表'||tab==='回收站'" class="split">
    <aside v-if="!mobile || !detail" class="panel">
      <el-input v-model="query" placeholder="查找名称、类型或标签" clearable />
      <div class="scroll">
        <button v-for="t in filtered" :key="t._id" class="pick" :class="{chosen:t._id===selected}" @click="select(t._id)">
          <div class="line"><b>{{ t.name }}</b><el-tag :type="t.priority==='紧急'?'danger':'info'">{{ t.priority }}</el-tag></div>
          <small>{{ names[t.parent] ? names[t.parent]+' / ' : '' }}{{ t.type }} · {{ t.status }}</small>
        </button>
        <el-empty v-if="!filtered.length" description="没有符合条件的目标" />
      </div>
    </aside>
    <article v-if="current && (!mobile || detail)" class="panel">
      <el-button v-if="mobile" link @click="detail=false">‹ 返回列表</el-button>
      <div class="line">
        <h2>{{ current.name }}</h2>
        <div class="tools">
          <el-button v-if="!current.deleted" @click="edit(current)">编辑</el-button>
          <el-button :type="current.deleted?'primary':'danger'" plain @click="toggle">{{ current.deleted?'恢复':'删除' }}</el-button>
        </div>
      </div>
      <p class="hint my-3">{{ current.type }} · {{ current.status }} · {{ current.priority }}优先级</p>
      <p>{{ current.description || '尚未填写描述' }}</p>
      <div class="tools my-3"><el-tag v-for="tag in current.tags" :key="tag">{{ tag }}</el-tag></div>
      <nav v-if="mobile" class="phone-tabs" aria-label="目标资料">
        <button v-for="v in ['概览','关联资料','目标关系','时间线','匹配规则','变更记录']" :key="v" :aria-pressed="part===v" @click="part=v">{{ v }}</button>
      </nav>
      <el-tabs v-else v-model="part">
        <el-tab-pane v-for="label in ['概览','关联资料','目标关系','时间线','匹配规则','变更记录']" :key="label" :name="label" :label="label" />
      </el-tabs>
      <div v-if="part==='概览'" class="stack">
        <div v-if="current.parent">上级目标 · <el-button link type="primary" @click="select(current.parent)">{{ names[current.parent] }}</el-button></div>
        <div v-for="(v,k) in current.attributes" :key="k" class="line"><b>{{ k }}</b><span>{{ v }}</span></div>
        <div class="tools"><el-button v-for="t in children" :key="t._id" @click="select(t._id)">下级 · {{ t.name }}</el-button></div>
        <h3>近 7 日新增关联 · {{ linked.length }} 条累计</h3>
        <div v-for="d in trend" :key="d.date" class="line"><small>{{ d.date }}</small><div class="track flex-1"><i :style="{width:d.width+'%'}"></i></div><b>{{ d.count }}</b></div>
      </div>
      <div v-else-if="part==='匹配规则'" class="stack">
        <p class="hint">跟踪中的目标定期扫描。每条规则取最近 200 条命中，已拒绝的资料不会再次推荐。</p>
        <div v-for="r in current.rules" :key="r.name" class="item">{{ r.name }} · {{ r.enabled?(r.review?'人工审核':'直接关联'):'已关闭' }}</div>
        <div v-if="!current.deleted" class="tools"><el-button @click="edit(current)">配置规则</el-button><el-button :loading="busy" @click="scan(false)">立即匹配</el-button><el-button :loading="busy" @click="scan(true)">AI 推荐</el-button></div>
      </div>
      <template v-else-if="part==='时间线'||part==='变更记录'">
        <div v-for="item in timeline" :key="item._id" class="item"><small>{{ time(item.at) }}</small><p>{{ item.event }} · {{ item.detail }}</p></div>
        <el-empty v-if="!timeline.length" description="暂无记录" />
      </template>
      <template v-else>
        <div class="tools">
          <el-input v-model="search" placeholder="筛选已关联资料" clearable />
          <el-button v-if="!current.deleted" type="primary" @click="openLink">添加关联</el-button>
        </div>
        <div v-for="l in shown" :key="l._id" class="item">
          <small>{{ kinds[l.kind] }} · {{ l.relation }} {{ l.kind==='target'?arrow(l):'' }} · {{ time(l.at) }}</small>
          <div class="line">
            <el-button v-if="l.kind==='target'" link type="primary" @click="select(other(l))">{{ names[other(l)] }}</el-button>
            <router-link v-else :to="href(l)">{{ l.label }}</router-link>
            <el-button v-if="!current.deleted" link type="danger" @click="link(l,'remove')">解除</el-button>
          </div>
          <p class="hint">{{ l.description }}</p>
        </div>
        <el-empty v-if="!shown.length" description="暂无匹配关联" />
      </template>
    </article>
    <div v-else-if="!mobile" class="panel"><el-empty description="选择一个目标查看关联资料" /></div>
  </section>
  <section v-else-if="tab==='关系图谱'" class="panel">
    <p class="hint">点击节点打开目标，拖动节点调整布局。虚线表示上下级关系。</p>
    <div ref="graph" style="height:58vh"></div>
  </section>
  <section v-else-if="tab==='待确认'" class="panel">
    <div v-for="l in pending" :key="l._id" class="item">
      <small>{{ names[l.target] }} · {{ l.description }}</small>
      <div class="line"><router-link :to="href(l)">{{ l.label }}</router-link>
      <div class="tools"><el-button @click="link(l,'rejected')">拒绝</el-button><el-button type="primary" @click="link(l,'linked')">确认关联</el-button></div></div>
    </div>
    <el-empty v-if="!pending.length" description="没有待确认的资料" />
  </section>
  <section v-else class="panel stack">
    <div class="tools"><el-button v-for="(fields,k) in data.types" :key="k" @click="typeName=k; typeFields=[...fields]">{{ k }} · {{ fields.length }}</el-button></div>
    <label>类型名称<el-input v-model="typeName" placeholder="选择已有类型，或填写新名称" /></label>
    <label>自定义字段<el-select v-model="typeFields" multiple allow-create filterable default-first-option placeholder="输入字段名称后按回车" /></label>
    <el-button type="primary" :disabled="!typeName.trim()" @click="send('types',{name:typeName,fields:typeFields})">保存类型</el-button>
  </section>
  <details v-if="mobile && !detail" class="panel mt-4">
    <summary>其他资料入口</summary>
    <div class="phone-tabs"><router-link v-for="(label,path) in {'/search':'检索','/target/highlights':'重点实体','/target/wiki':'专题 Wiki','/evidence/chains':'证据链'}" :key="path" :to="path" class="py-3">{{ label }}</router-link></div>
  </details>
  <el-drawer v-model="editing" :size="mobile?'100%':'620px'" class="sheet" title="目标资料与规则" :close-on-click-modal="false">
    <div v-if="draft" class="stack">
      <nav v-if="mobile" class="phone-switch">
        <button :aria-pressed="!rulesOnly" @click="rulesOnly=false">基本资料</button>
        <button :aria-pressed="rulesOnly" @click="rulesOnly=true">规则 · {{ draft.rules.length }}</button>
      </nav>
      <div v-show="!mobile || !rulesOnly" class="stack">
      <label>名称<el-input v-model="draft.name" maxlength="100" /></label>
      <div class="pair">
        <label>类型<el-select v-model="draft.type"><el-option v-for="k in Object.keys(data.types)" :key="k" :value="k" /></el-select></label>
        <label>上级目标<el-select v-model="draft.parent" clearable filterable placeholder="无" :value-on-clear="''"><el-option v-for="t in live.filter(t=>t._id!==draft.id)" :key="t._id" :value="t._id" :label="t.name" /></el-select></label>
        <label>状态<el-select v-model="draft.status"><el-option v-for="v in ['待跟踪','跟踪中','暂停','已归档']" :key="v" :value="v" /></el-select></label>
        <label>优先级<el-select v-model="draft.priority"><el-option v-for="v in ['低','普通','高','紧急']" :key="v" :value="v" /></el-select></label>
      </div>
      <label>标签<el-select v-model="draft.tags" multiple filterable allow-create default-first-option placeholder="按回车添加标签" /></label>
      <label>描述<el-input v-model="draft.description" type="textarea" /></label>
      <label v-for="k in data.types[draft.type]" :key="k">{{ k }}<el-input v-model="draft.attributes[k]" /></label>
      </div>
      <div v-show="!mobile || rulesOnly" class="stack">
      <h2>自动匹配</h2>
      <div v-for="(r,i) in draft.rules" :key="i" class="panel stack">
        <div class="tools"><el-input v-model="r.name" placeholder="规则名" /><el-switch v-model="r.enabled" /><el-button link type="danger" @click="draft.rules.splice(i,1)">删除规则</el-button></div>
        <el-checkbox-group v-model="r.kinds"><el-checkbox v-for="k in ['article','forum','post']" :key="k" :value="k">{{ kinds[k] }}</el-checkbox></el-checkbox-group>
        <div v-for="(group,g) in r.groups" :key="g">
          <small>{{ g?'或者，满足以下全部条件':'满足以下全部条件' }}</small>
          <div v-for="(c,j) in group" :key="j" class="tools my-2">
            <el-select v-model="c.field"><el-option v-for="(label,k) in fields" :key="k" :label="label" :value="k" /></el-select>
            <el-input v-model="c.value" placeholder="关键词" />
            <el-checkbox v-model="c.exclude">排除</el-checkbox>
            <el-button text @click="group.length===1?r.groups.splice(g,1):group.splice(j,1)">移除</el-button>
          </div>
          <el-button link type="primary" @click="group.push(clause())">＋ 并且</el-button>
        </div>
        <el-button @click="r.groups.push([clause()])">＋ 或者</el-button>
        <el-checkbox v-model="r.review">匹配后先人工确认</el-checkbox>
      </div>
      <el-button @click="draft.rules.push({name:'规则 '+(draft.rules.length+1),enabled:true,review:true,kinds:['article','forum','post'],groups:[[clause()]]})">添加规则</el-button>
      </div>
    </div>
    <template #footer><el-button @click="editing=false">取消</el-button><el-button type="primary" :loading="busy" @click="save">保存目标</el-button></template>
  </el-drawer>
  <el-drawer v-model="linking" :size="mobile?'100%':'500px'" title="关联资料" class="sheet">
    <div class="stack">
      <el-select v-model="form.kind" @change="lookup"><el-option v-for="(v,k) in kinds" :key="k" :label="v" :value="k" /></el-select>
      <el-input v-model="term" placeholder="按名称、关键词或 ID 检索" @keyup.enter="lookup"><template #append><el-button @click="lookup">查找</el-button></template></el-input>
      <div :class="mobile?'stack':'pair'"><el-input v-model="form.relation" placeholder="关系名称" /><el-select v-if="form.kind==='target'" v-model="form.direction"><el-option label="当前目标指向对方" value="out"/><el-option label="对方指向当前目标" value="in"/><el-option label="双向" value="both"/></el-select></div>
      <el-input v-model="form.description" placeholder="说明" />
      <button v-for="row in results" :key="row.key" class="pick" @click="link({...form,key:row.key},'linked')">＋ {{ row.label }}<small>{{ row.key }}</small></button>
      <el-empty v-if="!results.length" description="暂无候选" />
    </div>
  </el-drawer>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount, watch, nextTick } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as echarts from 'echarts'
import { request } from '@/utils/request'
import { useMobileViewport } from '@/composables/useMobileViewport'

const { isMobile: mobile } = useMobileViewport()
const data=ref({items:[],links:[],events:[],types:{}})
const kinds={target:'目标',article:'文章',forum:'论坛',post:'贴文',wiki:'专题 Wiki',evidence:'证据链',blueprint:'行动蓝图',action:'行动',schedule:'定时任务',alert:'告警规则',alarm:'告警记录',analysis:'AI 分析',platform:'平台'}
const fields={all:'所有字段',title:'标题',clean_content:'正文',platform:'平台',author_name:'作者',tags:'标签',language:'语言',section:'板块'}
const tab=ref('目标列表'),part=ref('概览'),selected=ref(''),query=ref(''),detail=ref(false)
const rulesOnly=ref(false)
const typeName=ref(''),typeFields=ref([]),draft=ref(null),editing=ref(false),busy=ref(false)
const linking=ref(false),form=ref({}),term=ref(''),results=ref([]),search=ref(''),graph=ref()
const live=computed(()=>data.value.items.filter(t=>!t.deleted))
const names=computed(()=>Object.fromEntries(live.value.map(t=>[t._id,t.name])))
const pending=computed(()=>data.value.links.filter(l=>l.state==='pending'&&names.value[l.target]))
const valid=computed(()=>data.value.links.filter(l=>l.state==='linked'&&names.value[l.target]&&(l.kind!=='target'||names.value[l.key])))
const overview=computed(()=>({'目标总数':live.value.length,'跟踪中':live.value.filter(t=>t.status==='跟踪中').length,'已关联':valid.value.length,'待确认':pending.value.length}))
const filtered=computed(()=>data.value.items.filter(t=>t.deleted===(tab.value==='回收站')&&[t.name,t.type,...t.tags].join(' ').toLowerCase().includes(query.value.trim().toLowerCase())))
const current=computed(()=>data.value.items.find(t=>t._id===selected.value&&t.deleted===(tab.value==='回收站')))
const children=computed(()=>live.value.filter(t=>t.parent===selected.value))
const linked=computed(()=>valid.value.filter(l=>l.target===selected.value||l.kind==='target'&&l.key===selected.value))
const shown=computed(()=>linked.value.filter(l=>(l.kind==='target')===(part.value==='目标关系')&&[l.label,l.description,kinds[l.kind]].join(' ').includes(search.value)))
const timeline=computed(()=>[...data.value.events,...(part.value==='时间线'?[...(data.value.activity||[]),...linked.value.map(l=>({...l,at:l.date||l.at,event:kinds[l.kind],detail:l.label}))]:[])].sort((a,b)=>new Date(b.at)-new Date(a.at)))
const trend=computed(()=>{
  const days=Array.from({length:7},(_,i)=>new Date(Date.now()-(6-i)*86400000).toLocaleDateString())
  const n=days.map(date=>linked.value.filter(l=>new Date(l.at).toLocaleDateString()===date).length)
  return days.map((date,i)=>({date,count:n[i],width:n[i]*100/Math.max(1,...n)}))
})
const time=v=>new Date(v).toLocaleString()
const clause=()=>({field:'all',value:'',exclude:false})
const other=l=>l.target===selected.value?l.key:l.target
const arrow=l=>l.direction==='both'?'↔':(l.direction==='out')===(l.target===selected.value)?'→':'←'
const href=l=>({evidence:'/evidence/chains/'+l.key,blueprint:'/action/blueprints/'+l.key+'/edit',action:'/action/'+l.key,schedule:'/action/tasks',alert:'/alert',alarm:'/alert',analysis:'/agent/analysis/'+l.key}[l.kind]||'/details/'+l.kind+'/'+encodeURIComponent(l.key))
let seq=0,lookupId=0,chart,observer
/** 刷新目录并丢弃先前目标的迟到响应。 */
async function reload(){
  const id=++seq
  const res=await request.get('/studio/targets',{id:selected.value})
  if(id!==seq)return
  data.value=res.data
  if(mobile.value && !current.value)detail.value=false
  if(!selected.value&&!mobile.value&&filtered.value.length) select(filtered.value[0]._id)
}
/** 在手机进入独立详情视图。 */
function select(id){
  selected.value=id
  search.value=''
  tab.value=names.value[id]?'目标列表':'回收站'
  part.value='概览'
  detail.value=mobile.value
  if(mobile.value)window.scrollTo(0,0)
  reload()
}
/** 保留未提交草稿，成功后刷新关联和统计。 */
async function send(path,body){
  if(busy.value)return
  busy.value=true
  try{
    const res=await request.post('/studio/'+path,body)
    if(path==='targets'){
      selected.value=res.data
      editing.value=false
      detail.value=mobile.value&&!body.deleted
      tab.value='目标列表'
    }
    linking.value=false
    await reload()
    ElMessage.success(path==='match'?'新增 '+res.data+' 条':'已保存')
  }catch{ /* 请求层展示错误 */ }finally{busy.value=false}
}
/** 复制目标并保留并发版本号。 */
function edit(t){
  draft.value=t?{...JSON.parse(JSON.stringify(t)),id:t._id}:{name:'',type:'人物',description:'',tags:[],status:'待跟踪',priority:'普通',parent:'',rules:[],attributes:{}}
  rulesOnly.value=Boolean(t && part.value==='匹配规则')
  editing.value=true
}
/** 校验动态条件并保存。 */
function save(){
  if(!draft.value.name.trim()){
    rulesOnly.value=false
    return ElMessage.warning('请填写目标名称')
  }
  if(draft.value.rules.some(r=>!r.name||!r.groups.length||!r.kinds.length||r.groups.flat().some(c=>!c.value.trim()))) {
    rulesOnly.value=true
    return ElMessage.warning('请填写规则名称、资料类型及匹配条件')
  }
  send('targets',draft.value)
}
/** 回收站保留目标及全部关系。 */
async function toggle(){
  const t=current.value
  if(!t.deleted&&!await ElMessageBox.confirm('移入回收站？关系会保留，恢复后重新显示。','删除目标').then(()=>true,()=>false))return
  send('targets',{...t,id:t._id,deleted:!t.deleted})
}
/** 人工确认模型调用后再提交推荐。 */
async function scan(ai){
  if(ai&&!await ElMessageBox.confirm('将向已配置模型发送目标名称、描述和最多 30 条候选标题或正文摘要。继续？','AI 推荐').then(()=>true,()=>false))return
  send('match',{target:selected.value,ai})
}
/** 打开关联选择器并加载当前类别。 */
function openLink(){
  form.value={target:selected.value,kind:part.value==='目标关系'?'target':'article',direction:'out',relation:'关联',description:''}
  linking.value=true
  term.value=''
  lookup()
}
/** 只接收当前选择器最新的查询结果。 */
async function lookup(){
  const id=++lookupId
  results.value=[]
  const res=await request.get('/studio/catalog',{kind:form.value.kind,q:term.value.trim()})
  if(id===lookupId)results.value=res.data.filter(r=>r.key!==selected.value)
}
/** 提交关联、确认或解除操作。 */
async function link(row,state){
  if(state==='remove'&&!await ElMessageBox.confirm('解除关联并保留原始资料？','解除关联').then(()=>true,()=>false))return
  send('links',{...row,state})
}
watch(tab,()=>{ if(!mobile.value)detail.value=false })
watch([tab,data],async()=>{
  observer?.disconnect()
  if(chart&&!chart.isDisposed())chart.dispose()
  if(tab.value!=='关系图谱')return
  await nextTick()
  if(!graph.value)return
  if(chart&&!chart.isDisposed())return
  chart=echarts.init(graph.value)
  const edges=valid.value.filter(l=>l.kind==='target').map(l=>({
    source:l.direction==='in'?l.key:l.target,target:l.direction==='in'?l.target:l.key,
    symbol:[l.direction==='both'?'arrow':'none','arrow'],label:{show:true,formatter:l.relation}
  }))
  for(const t of live.value)if(names.value[t.parent])edges.push({source:t.parent,target:t._id,lineStyle:{type:'dashed'}})
  chart.setOption({series:[{type:'graph',layout:'force',force:{repulsion:350,edgeLength:135},roam:true,draggable:true,
    symbolSize:28,label:{show:true,position:'bottom'},lineStyle:{color:'#7191bd',width:2},
    data:live.value.map(t=>({id:t._id,name:t.name,itemStyle:{color:t.priority==='紧急'?'#dc614f':'#2872cb'}})),links:edges}]})
  chart.on('click',p=>{if(p.dataType==='node')select(p.data.id)})
  observer=new ResizeObserver(()=>chart.resize())
  observer.observe(graph.value)
})
onMounted(reload)
onBeforeUnmount(()=>{observer?.disconnect();chart?.dispose()})
</script>
