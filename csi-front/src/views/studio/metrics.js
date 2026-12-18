/** 按 Run 去重，模型和子任务用量各自只计一次。 */
export function summarize(rows, prices) {
  const runs=new Map(),sessions=new Set(),duration=[],queue=[],first=[]
  let input=0,output=0,cached=0,calls=0,tools=0,cost=0,unknown=0,missing=0
  const children=new Set()
  for(const row of rows){
    if(runs.has(row._id))continue
    if(row.session_id)sessions.add(row.session_id)
    runs.set(row._id,row)
    for(const g of row.groups){
      if(g._id.child)children.add(row._id+':'+g._id.child)
      input+=g.input
      output+=g.output
      cached+=g.cached
      calls+=g.calls
      tools+=g.tools
      missing+=g.calls-g.metered
      const p=prices['price:'+g._id.model]
      if(p) cost+=(Math.max(0,g.input-g.cached)*p.input+g.output*p.output+g.cached*p.cached)/1e6
      else unknown+=g.calls
    }
  }
  let done=0,ended=0,running=0,queued=0,assessed=0,achieved=0,needsReview=0,awaiting=0,unmetered=0
  const outcomes = new Set(['succeeded','failed','incomplete','partial','needs_review'])
  for(const r of runs.values()){
    if(r.status==='completed')done++
    if(r.status==='running')running++
    if(r.status==='queued')queued++
    if(r.status==='awaiting_approval')awaiting++
    if(r.budget?.billing_uncertain)unmetered++
    if(['completed','failed','cancelled','interrupted'].includes(r.status)){
      ended++
      if(outcomes.has(r.task_outcome)){
        assessed++
        if(r.task_outcome==='succeeded')achieved++
        if(r.task_outcome==='needs_review')needsReview++
      }
    }
    if(!r.started_at)continue
    const start=Date.parse(r.started_at)
    const initialWait = r.queued_at ? Math.max(0, (start-Date.parse(r.queued_at))/1000) : null
    if(r.finished_at) {
      const elapsed = (Date.parse(r.finished_at)-start)/1000 - (r.waiting_seconds||0)
      const total = r.queue_seconds == null ? elapsed : (Date.parse(r.finished_at)-Date.parse(r.created_at))/1000
        - (r.waiting_seconds||0) - r.queue_seconds
      duration.push(Math.max(0, Number.isFinite(total) ? total : elapsed))
    }
    if(r.queue_seconds != null || initialWait != null)queue.push(r.queue_seconds ?? initialWait)
    const timestamps=r.groups.filter(g=>g.first).map(g=>Date.parse(g.first))
    if(timestamps.length)first.push((Math.min(...timestamps)-start)/1000)
  }
  duration.sort((a,b)=>a-b)
  const avg=arr=>arr.length?(arr.reduce((a,b)=>a+b,0)/arr.length).toFixed(2)+' 秒':'—'
  return {runs:runs.size,sessions:sessions.size,children:children.size,running,queued,
    ended,done,assessed,achieved,needsReview,awaiting,unmetered,
    achievement:assessed?(achieved*100/assessed).toFixed(1)+'%':'—',
    success:ended?(done*100/ended).toFixed(1)+'%':'—',avg:avg(duration),wait:avg(queue),first:avg(first),
    p95:duration.length?duration[Math.ceil(duration.length*.95)-1].toFixed(2)+' 秒':'—',
    input,output,cached,calls,tools,cost:cost.toFixed(5),unknown,missing}
}

/** 保留相同 Run 内属于当前分组的模型调用，跨标签的行不可相加。 */
export function groupRuns(rows, dimension, config){
  const groups=new Map()
  for(const row of rows){
    const keys=dimension==='model'?[...new Set(row.groups.map(g=>g._id.model))]:
      dimension==='tags'?config['tags:'+row.agent_id]?.tags||[]:
      dimension==='date'?[row.created_at.slice(0,10)]:
      dimension==='agent'?[row.agent_id]:[row[dimension]]
    if(!keys.length)keys.push(dimension==='model'?row.model:'未分类')
    for(const key of new Set(keys)){
      if(!groups.has(key))groups.set(key,[])
      groups.get(key).push(dimension==='model'?{...row,groups:row.groups.filter(g=>g._id.model===key)}:row)
    }
  }
  return Array.from(groups,([key,items])=>({key,label:dimension==='agent'?items[0].agent:key,...summarize(items,config)}))
    .sort((a,b)=>dimension==='date'?b.label.localeCompare(a.label):b.runs-a.runs)
}
