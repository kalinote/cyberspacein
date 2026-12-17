<template>
  <el-dialog v-model="open" title="AI 生成采集器" :fullscreen="mobile" width="min(820px, 94vw)"
    :close-on-click-modal="false" :show-close="!busy" :close-on-press-escape="!busy" append-to-body @closed="reset">
    <div class="draft" :class="{ phone: mobile }">
      <p v-if="mobile" class="step">第 {{ step + 1 }} 步，共 {{ last + 1 }} 步 · {{ step === last ? (feed && !hybrid ? '核对与确认' : '详情页与确认') : ['站点与栏目','首页列表','第二页列表'][step] }}</p>
      <template v-if="!mobile || !step">
        <div class="formats" role="group" aria-label="采集器模板">
          <button type="button" :disabled="busy" :aria-pressed="!feed" @click="selectTemplate('rules')">HTML 规则</button>
          <button type="button" :disabled="busy" :aria-pressed="feed && !hybrid" @click="selectTemplate('json_feed')">JSON 接口 · Python</button>
          <button type="button" :disabled="busy" :aria-pressed="hybrid" @click="selectTemplate('json_html')">JSON 列表 + HTML 详情</button>
        </div>
        <p v-if="hybrid">列表接口只需返回详情链接。提供同站 HTTPS 接口的 JSON 响应和一篇含标题、正文的静态 HTML 详情片段。</p>
        <p v-else-if="feed">适用于只读 HTTPS 列表接口。每页保留一个文章数组，每篇需有链接、标题和完整正文。支持根数组或最多两层对象。</p>
        <p v-else>适用于同站 HTTPS 静态文章列表。暂不支持登录或动态加载。</p>
      </template>
      <fieldset v-if="!mobile || !step" :disabled="busy">
        <label>站点标识<input v-model.trim="form.site" placeholder="daily_news" maxlength="64" autocapitalize="none"/></label>
        <label>名称<input v-model.trim="form.name" placeholder="示例日报" maxlength="80"/></label>
        <label>栏目<input v-model.trim="form.section" placeholder="新闻" maxlength="60"/></label>
        <label>版本<input v-model.trim="form.version" placeholder="1.0.0" maxlength="20"/></label>
        <label class="wide">{{ feed ? "接口地址" : "栏目地址" }}<input v-model.trim="form.start" type="url" placeholder="https://example.org/news"/></label>
      </fieldset>
      <fieldset v-if="feed && (!mobile || !step)" class="query" :disabled="busy">
        <label>列表请求方式
          <select v-model="method" @change="method === 'POST' && mode === 'next' && (mode = 'page')">
            <option value="GET">GET · 查询参数</option>
            <option value="POST">POST · JSON 请求体</option>
          </select>
        </label>
        <small v-if="post" class="notice">仅限已授权的只读查询。响应须为 JSON 对象。分页参数写入请求体，详情仍使用 GET。审核时在完整 JSON 中编辑请求对应的响应。</small>
        <div class="query-head">
          <b>固定参数（可选）</b>
          <button type="button" :disabled="fixedParams.length >= 12" @click="fixedParams.push({ name:'', value:'' })">添加固定参数</button>
        </div>
        <small>接口地址不含查询参数。只填写公开原值，平台自动编码，并在每次列表请求中携带。</small>
        <small v-if="fixedParams.length" class="notice">参数会写入源码和审核样本。禁止填写密钥、登录凭据、动态签名或网址。</small>
        <component v-for="(item, i) in fixedParams" :key="i" :is="mobile ? 'details' : 'div'"
          class="query-item" :class="{ located:post || item.location }" :open="mobile && i === fixedParams.length - 1">
          <summary v-if="mobile">参数 {{ i + 1 }} · {{ item.name || '待填写' }}</summary>
          <label>参数名<input v-model.trim="item.name" placeholder="如 channel" maxlength="48" autocapitalize="none" autocomplete="off"/></label>
          <label v-if="post || item.location">参数位置
            <select :value="item.location || 'query'" @change="item.location = $event.target.value">
              <option value="query">网址查询</option><option value="body" :disabled="!post">请求体文本</option>
            </select>
          </label>
          <label>公开值<input v-model="item.value" placeholder="如 科技新闻" maxlength="128" autocomplete="off"/></label>
          <button type="button" :aria-label="'移除固定参数 ' + (i+1)" @click="fixedParams.splice(i, 1)">移除</button>
        </component>
      </fieldset>
      <label v-if="!mobile || !step" class="consent"><input v-model="paged" type="checkbox" :disabled="busy"/>采集多页，提供第二页样本</label>
      <fieldset v-if="feed && paged && (!mobile || !step)" :disabled="busy">
        <label>翻页方式
          <select v-model="mode">
            <option v-for="(name, key) in modes" :key="key" :value="key" :disabled="post && key === 'next'">{{ name }}</option>
          </select>
        </label>
        <template v-if="pagination">
          <label>请求参数名<input v-model.trim="pagination.param" maxlength="48"/></label>
          <label v-if="mode === 'cursor'" class="wide">下一页游标路径<input v-model.trim="pagination.cursor_path" placeholder="meta.next_cursor"/></label>
          <label v-else>{{ mode === 'page' ? '起始页码' : '起始偏移量' }}<input v-model.number="pagination.start" type="number" min="0" max="1000000"/></label>
          <template v-if="mode === 'cursor'">
            <label>首请求游标
              <select v-model="seed">
                <option value="omit">不传</option><option value="empty">传空字符串</option>
                <option value="text">公开文本</option><option value="number">整数</option>
              </select>
            </label>
            <label v-if="seed === 'text' || seed === 'number'">初始值<input v-model="initialCursor" :type="seed === 'number' ? 'number' : 'text'" maxlength="128" autocomplete="off"/></label>
            <label class="consent"><input type="checkbox" v-model="withPage"/>同时传页码</label>
            <template v-if="withPage">
              <label>联动页码参数<input v-model.trim="pageParam" maxlength="48"/></label>
              <label>起始页码<input v-model.number="pageStart" type="number" min="0" max="1000000"/></label>
            </template>
            <small v-if="seed !== 'omit'" class="wide notice">初始值会写入源码和样本，请勿填入登录凭据或签名。</small>
          </template>
          <label>条数参数名<input v-model.trim="pagination.size_param" maxlength="48" placeholder="如 limit"/></label>
          <label>每页条数<input v-model.number="pagination.size" type="number" min="1" max="100"/></label>
          <small class="wide">{{ mode === 'offset' ? '偏移量按每页条数递增，必须填写条数参数。' : '条数参数名和每页条数可同时留空。' }}接口地址不含查询参数。</small>
        </template>
        <label>页数上限<input v-model.number="limits.max_pages" type="number" min="2" max="100"/></label>
        <label>请求预算<input v-model.number="limits.request_budget" type="number" min="2" max="2000"/></label>
        <label class="strategy">附加停止条件
          <select v-model="limits.stop">
            <option v-for="(label, key) in stops" :key="key" :value="key">{{ label }}</option>
          </select>
        </label>
        <label v-if="limits.stop === 'short' && !pagination?.size">满页条数<input v-model.number="limits.short_size" type="number" min="1" max="100"/></label>
        <label v-if="['has_more','is_end'].includes(limits.stop)" class="wide">布尔字段路径<input v-model.trim="limits.flag_path" placeholder="meta.hasMore" maxlength="195"/></label>
        <small v-if="limits.stop === 'short'" class="wide">按去重前的数组长度判断。请提供完整首页，末页仍会采集。</small>
      </fieldset>
      <section v-if="feed && paged && (!mobile || !step || step === last)" class="estimate" :class="{ over:estimate.over }" aria-live="polite">
        <b>{{ limits.max_pages }} 页上限 · 预算 {{ limits.request_budget }} 次 · {{ stops[limits.stop] }}</b>
        <div v-if="estimate.unknown">待填写每页条数或列表样本后估算详情请求。</div>
        <div v-else>预计列表 {{ limits.max_pages }} 次 + 详情 {{ estimate.details }} 次，共 {{ estimate.total }} 次。</div>
        <strong v-if="estimate.over">预计超额，按当前估算可采 {{ estimate.fullPages }} 个完整页。建议降低页数上限。</strong>
        <small>按设定条数或最大样本页估算，不扣除重复文章。预算不足将报错。重定向另计入 SDK 的 2000 次上限。</small>
      </section>
      <p v-if="paged && (!mobile || step === 1 || step === 2)">
        {{ feed ? hints[mode] + '两页数组路径和文章字段须相同。' : '首页保留唯一的下一页链接。两页只保留文章和翻页链接，其他同站链接也会计入预期。' }}
      </p>
      <div class="samples" :class="{ paged: paged && (!feed || hybrid), single: feed && !hybrid && !paged }">
        <label v-for="[key, label, placeholder] in visibleFragments" :key="key">
          {{ label }}
          <textarea v-model="form[key]" :disabled="busy" :rows="mobile ? 10 : 7" maxlength="65536"
            :placeholder="placeholder"/>
          <input type="file" :accept="feed && key !== 'detail' ? '.json,.txt' : '.html,.htm,.txt'" :disabled="busy" @change="readFragment($event,key)"/>
        </label>
      </div>
      <template v-if="!mobile || step === last">
        <template v-if="feed">
          <p v-if="mobile">{{ form.site }} · {{ form.version }} · {{ method }} · {{ paged ? modes[mode] : '单页' }} JSON 样本</p>
          <p v-if="mobile && fixedParams.length" class="notice">列表固定参数 · {{ fixedParams.map(item => item.name).join('、') }}。原值会写入候选源码和样本。</p>
          <p v-if="hybrid">模型只接收字段及页面结构统计。生成的 Python 代码会逐篇读取详情。审核时请核对链接字段、标题及正文选择器，并按地址替换详情样本。</p>
          <p v-else>模型只接收字段统计。平台按模板生成 collector.py，字段名会写入源码。请在审核时核对字段映射和全文，再批准离线试跑。</p>
        </template>
        <p v-else>只向配置的模型发送元素结构统计。生成后进入静态校验，审核时请核对规则并替换占位样本。</p>
        <label class="consent"><input v-model="form.authorized" type="checkbox" :disabled="busy"/>我有权采集此站点，已移除凭据及个人信息</label>
      </template>
      <p v-if="error" role="alert">{{ error }}</p>
    </div>
    <template #footer>
      <el-button :disabled="busy" @click="step && mobile ? back() : open = false">{{ mobile && step ? '上一步' : '取消' }}</el-button>
      <el-button type="primary" :loading="busy" @click="submit">{{ mobile && step < last ? '下一步' : '生成并提交审核' }}</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, ref } from 'vue'
import { request } from '@/utils/request'
import { draftProblem, requestEstimate } from '@/utils/runtimeCenter'

const props = defineProps({ mobile: Boolean })
const open = defineModel({ type: Boolean })
const emit = defineEmits(['created'])
const paged = ref(false)
const fixedParams = ref([])
const method = ref('GET')
const post = computed(() => method.value === 'POST')
const seed = ref('omit'), initialCursor = ref('')
const withPage = ref(false), pageParam = ref('pageNum'), pageStart = ref(1)
const modes = { next:'下一页地址', page:'页码', offset:'偏移量', cursor:'游标' }
const hints = {
  next:'首页数组外层应有唯一的 next 或 nextUrl 等下一页地址字段。',
  page:'页码每次加一。',
  offset:'第二页偏移量为起始值加每页条数。',
  cursor:'首页数组外层需保留游标字段，可将值替换为占位文本。'
}
const defaults = {
  page:{ mode:'page', param:'page', start:1, size_param:'', size:'' },
  offset:{ mode:'offset', param:'offset', start:0, size_param:'limit', size:20 },
  cursor:{ mode:'cursor', param:'cursor', cursor_path:'', size_param:'', size:'' }
}
const mode = ref('next')
const options = ref(structuredClone(defaults))
const pagination = computed(() => feed.value && paged.value ? options.value[mode.value] : undefined)
const stops = { default:'沿用翻页规则', short:'不足一页时停止', has_more:'字段为 false 时停止', is_end:'字段为 true 时停止' }
const initialLimits = { max_pages:100, request_budget:2000, stop:'default', short_size:'', flag_path:'' }
const limits = ref({ ...initialLimits })
const policy = computed(() => {
  const { max_pages, request_budget, stop, short_size, flag_path } = limits.value
  const value = { max_pages, request_budget, stop }
  if (stop === 'short') value.short_size = pagination.value?.size || short_size
  if (['has_more','is_end'].includes(stop)) value.flag_path = flag_path
  return value
})
const estimate = computed(() => requestEstimate({ ...form.value, policy:policy.value, pagination:pagination.value }))
const last = computed(() => paged.value ? 3 : 2)
const initial = { template:'rules', site:'', name:'', section:'', version:'1.0.0', start:'', listing:'', second_listing:'', detail:'', authorized:false }
const form = ref({ ...initial }), step = ref(0), error = ref(''), busy = ref(false)
const hybrid = computed(() => form.value.template === 'json_html')
const feed = computed(() => form.value.template !== 'rules')
const visibleFragments = computed(() => {
  const items = feed.value
    ? [['listing', '首页 JSON 响应', '粘贴首页 JSON 响应']]
    : [['listing', '列表页片段', paged.value ? '粘贴含同站文章链接和下一页链接的 HTML' : '粘贴含同站文章链接的列表 HTML，去掉菜单与分页']]
  if (paged.value) items.push(feed.value
    ? ['second_listing', '第二页 JSON 响应', '粘贴第二页 JSON 响应']
    : ['second_listing', '第二页列表片段', '粘贴第二页的文章列表 HTML'])
  if (!feed.value || hybrid.value) items.push(['detail', '详情页片段', '粘贴含标题和正文的文章 HTML，保留外层容器'])
  return props.mobile ? items.filter((_, i) => step.value === i + 1) : items
})

const samples = {}
const queries = {}
function selectTemplate(template) {
  const { listing, second_listing, detail } = form.value
  samples[form.value.template] = { listing, second_listing, detail }
  if (feed.value) queries[form.value.template] = {
    fixed:fixedParams.value, method:method.value, seed:seed.value, initial:initialCursor.value,
    withPage:withPage.value, page:pageParam.value, start:pageStart.value
  }
  const saved = queries[template]
  fixedParams.value = saved?.fixed || []
  method.value = saved?.method || 'GET'
  if (post.value && mode.value === 'next') mode.value = 'page'
  seed.value = saved?.seed || 'omit'
  initialCursor.value = saved?.initial ?? ''
  withPage.value = !!saved?.withPage
  pageParam.value = saved?.page ?? 'pageNum'
  pageStart.value = saved?.start ?? 1
  form.value = { ...form.value, template, authorized:false, ...(samples[template] || { listing:'', second_listing:'', detail:'' }) }
  error.value = ''
}
function reset() {
  delete samples.rules
  delete samples.json_feed
  delete samples.json_html
  delete queries.json_feed
  delete queries.json_html
  method.value = 'GET'
  fixedParams.value = []
  seed.value = 'omit'
  initialCursor.value = ''
  withPage.value = false
  pageParam.value = 'pageNum'
  pageStart.value = 1
  limits.value = { ...initialLimits }
  mode.value = 'next'
  options.value = structuredClone(defaults)
  paged.value = false
  form.value = { ...initial }
  step.value = 0
  error.value = ''
}
function back() {
  step.value--
  error.value = ''
}
async function readFragment(event, key) {
  const file = event.target.files[0]
  event.target.value = ''
  if (!file) return
  if (file.size > 65536) {
    error.value = '请选择不超过 64 KiB 的样本文件'
    return
  }
  const active = form.value
  try {
    active[key] = await file.text()
    error.value = ''
  } catch { error.value = '无法读取文件，请粘贴样本内容' }
}
async function submit() {
  if (busy.value) return
  const data = { ...form.value, second_listing: paged.value ? form.value.second_listing : '' }
  if (feed.value && post.value) data.method = 'POST'
  if (feed.value && fixedParams.value.length) data.fixed_params = fixedParams.value
  if (feed.value && paged.value) data.policy = policy.value
  if (pagination.value) {
    data.pagination = { ...pagination.value }
    if (mode.value === 'cursor') {
      if (seed.value === 'empty') data.pagination.initial_cursor = ''
      if (['text','number'].includes(seed.value)) {
        const value = initialCursor.value
        if (String(value).trim() === '' || (seed.value === 'number' && !Number.isSafeInteger(Number(value)))) {
          error.value = '请填写有效的初始游标值'
          return
        }
        data.pagination.initial_cursor = seed.value === 'text' ? String(value).trim() : Number(value)
      }
      if (withPage.value) Object.assign(data.pagination, { page_param:pageParam.value, start:pageStart.value })
    }
    if (data.pagination.size === '') delete data.pagination.size
  }
  error.value = draftProblem(data, props.mobile ? step.value : last.value, paged.value)
  if (error.value) return
  if (props.mobile && step.value < last.value) {
    step.value++
    return
  }
  busy.value = true
  try {
    const res = await request.post('/action/local/collector-drafts', data)
    open.value = false
    emit('created', res.data.id)
  } catch (e) { error.value = e.message || '生成失败，请重试' }
  finally { busy.value = false }
}
</script>

<style scoped>
.draft{color:#344967;line-height:1.6}
fieldset,.samples{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;border:0;padding:0;margin:16px 0}
fieldset{grid-template-columns:repeat(4,minmax(0,1fr))}
label{display:grid;min-width:0;gap:5px;font-weight:600}
.wide{grid-column:1/-1}
select,input,textarea{width:100%;box-sizing:border-box;min-width:0;color:#213752;border:1px solid #cbd6e5;padding:10px;border-radius:8px;font:inherit;font-weight:400}
textarea{font:14px/1.5 monospace;resize:vertical}
input[type=file],input[type=checkbox]{width:auto;padding:0;border:0}
.consent{display:flex;align-items:center;gap:8px}
[role=alert]{color:#b42318}
.formats{display:flex;gap:6px;padding:4px;border-radius:10px;background:#edf2f8}
.formats button{flex:1;min-height:42px;background:transparent;border:0;border-radius:7px;color:#405776;cursor:pointer}
.formats button[aria-pressed=true]{background:white;color:#185ab1;font-weight:650;box-shadow:0 1px 4px #182c4720}
.single label,.paged label:last-child{grid-column:1/-1}
.phone .formats{flex-direction:column}
.phone .formats button{text-align:left;padding:0 14px}
.phone fieldset,.phone .samples{display:flex;flex-direction:column}
.phone select,.phone input,.phone textarea{font-size:16px}
.strategy{grid-column:span 2}
.estimate{padding:12px;background:#eff6ff;border-radius:8px}
.estimate small,.estimate strong{display:block}
.estimate.over{background:#fff4df;color:#824406}
.phone .estimate{margin:12px 0}
.query{display:flex;flex-direction:column;gap:6px;padding:12px;border:1px solid #dbe5ef;border-radius:10px;min-width:0}
.query-head{display:flex;align-items:center;gap:8px;justify-content:space-between}
.query button{color:#185ab1;background:#edf4ff;border:0;border-radius:8px;padding:9px 12px;cursor:pointer}
.query button:disabled{opacity:.5;cursor:default}
.query-item{display:grid;grid-template-columns:2fr 3fr auto;align-items:end;gap:10px;margin-top:6px}
.query-item.located{grid-template-columns:2fr 2fr 3fr auto}
.query-item button{color:#9b391e;background:#fff3eb;min-height:44px}
.notice{color:#92400e;overflow-wrap:anywhere}
.phone .query-item{display:block;border-top:1px solid #dbe5ef;min-width:0}
.phone .query-item summary{padding:12px 0;font-weight:600;overflow-wrap:anywhere}
.phone .query-item label{margin-bottom:10px}
.phone .query button{min-height:44px;flex-shrink:0}
.phone .query-item button{width:100%}
.step{color:#175ba4;font-weight:600}
</style>
