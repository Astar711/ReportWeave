<script setup lang="ts">
import ProgressBar from './ProgressBar.vue'
import {profileName} from './display'
import {ref,computed,onMounted,watch} from 'vue'
import {catalog} from '../knowledge/libraryApi'
import {message} from '../../shared/api/http'
import * as api from './api'
import BenchmarkPanel from './BenchmarkPanel.vue'
import HistoryPanel from './HistoryPanel.vue'
import BuildPanel from './BuildPanel.vue'
import UploadTrial from './UploadTrial.vue'
import ParameterForm from './ParameterForm.vue'

const libraries=ref<Awaited<ReturnType<typeof catalog>>>([])
const kb=ref(''), document=ref(''), selected=ref(''), busy=ref(false), error=ref(''), note=ref('')
const view=ref<api.LibraryState>(), fields=ref<Awaited<ReturnType<typeof api.schema>>>()
const form=ref<api.Options>({name:'',slicing:{},retrieval:{}})
const page=ref(1),query=ref(''),tab=ref('检索调试')
const preview=ref<Awaited<ReturnType<typeof api.sample>>>()
const trace=ref<Awaited<ReturnType<typeof api.debug>>>()
const active=computed(()=>view.value?.releases[0])
const stages:Record<string,string>={bm25:'关键词召回',dense:'向量召回',rrf:'融合',rerank:'精排',context:'最终证据'}
const profile=(id?:string)=>view.value?.profiles.find(p=>p.id===id)
const dirty=computed(()=>JSON.stringify(profile(selected.value)?.config)!==JSON.stringify(form.value))
function reset(){ trace.value=undefined; preview.value=undefined; error.value='';note.value='' }
watch([document,page,query,form],reset,{deep:true,flush:'sync'})
function load(id:string){
  selected.value=id
  const snapshot=profile(id)
  const defaults=(s:api.Schema)=>Object.fromEntries(Object.entries(s).map(([k,v])=>[k,v.default]))
  form.value=snapshot?JSON.parse(JSON.stringify(snapshot.config)):
    {name:'均衡检索',retrieval:defaults(fields.value!.retrieval),slicing:defaults(fields.value!.slicing)}
}
const operation=ref('')
async function run(action:()=>Promise<void>,label=''){
  if(busy.value)return
  operation.value=label;busy.value=true;reset()
  try{await action()}catch(e){error.value=message(e)}finally{busy.value=false;operation.value=''}
}
async function updateBindings(){
  // 重复上传和跨库绑定均以后端为准，保留用户尚未保存的实验参数。
  const current=view.value
  if(!current)return
  try{
    const next=await api.state(kb.value)
    if(current!==view.value)return
    current.bound_count=next.bound_count
    current.documents=next.documents
    if(!document.value)document.value=next.documents[0]?.document_version_id||''
  }catch{
    if(current===view.value)error.value='入库成功，绑定信息刷新失败，请重新加载。'
  }
}
async function refresh(){
  view.value=undefined;document.value='';page.value=1;query.value=''
  if(!kb.value)return
  view.value=await api.state(kb.value)
  document.value=view.value.documents[0]?.document_version_id||''
  load(active.value?.profile_id||'')
}
function init(){return run(async()=>{
  fields.value=await api.schema()
  const rows=[]
  for(let offset=0;;offset+=20){
    const batch=await catalog(offset)
    rows.push(...batch.filter(r=>r.status==='active'))
    if(batch.length<20)break
  }
  libraries.value=rows;kb.value=rows[0]?.id||''
  await refresh()
})}
onMounted(init)
function save(){return run(async()=>{
  const result=await api.save(kb.value,form.value)
  view.value=await api.state(kb.value);load(result.id);note.value='方案已保存，尚未切换线上策略。'
})}
function publish(id:string){
  if(!confirm('将此版本的在线参数应用于新问答？离线切分不会更改现有索引。'))return
  run(async()=>{
    await api.publish(kb.value,id,active.value?.id??null)
    await refresh();note.value='已发布。新问答将使用该检索方案。'
  })
}
function test(){return run(async()=>{
  if(tab.value==='切分预览')preview.value=await api.sample(kb.value,document.value,page.value,form.value.slicing)
  else trace.value=await api.debug(kb.value,document.value,query.value.trim(),form.value.retrieval)
},tab.value==='切分预览'?'正在解析并切分第 '+page.value+' 页':'正在检索年报')}
</script>

<template>
<section class="studio">
  <div class="line"><div><small>REPORTWEAVE / RAG</small><h1>检索工作台</h1></div>
    <select v-model="kb" aria-label="知识库" :disabled="busy" @change="run(refresh)">
      <option v-for="lib in libraries" :value="lib.id" :key="lib.id">{{lib.name}}</option>
    </select>
  </div>
  <p v-if="error" role="alert">{{error}} <button class="plain" @click="init">重新加载</button></p>
  <p v-else-if="note" role="status">{{note}}</p>
  <p v-else-if="!busy&&!kb">请先在知识库管理中创建可用知识库。</p>
  <fieldset v-if="view&&fields" :disabled="busy">
    <div class="line meta"><span class="badge">{{view.index_version?'索引已加载':'暂无索引'}}</span><span>已绑定 {{view.bound_count}} 份年报</span>
      <span>当前发布 · {{profileName(view.profiles,active?.profile_id)}}</span>
      <button class="plain" @click="run(refresh)">刷新</button></div>
    <div class="tabs"><button v-for="name in ['检索调试','切分预览','上传实验','质量评估','实验历史','索引构建','发布记录']" :key="name"
      :aria-pressed="tab===name" :class="{plain:tab!==name}" @click="tab=name;reset()">{{name}}</button></div>
    <article v-if="tab==='发布记录'" class="card">
      <h2>最近发布</h2><p v-if="!active">暂无发布记录。</p>
      <div class="line release" v-for="r in view.releases" :key="r.id">
        <strong>{{profileName(view.profiles,r.profile_id)}}</strong>
        <small>{{new Date(r.created_at).toLocaleString()}}</small>
        <button class="plain" @click="load(r.profile_id);tab='检索调试'">查看参数</button>
        <button :disabled="active?.profile_id===r.profile_id" @click="publish(r.profile_id)">
          {{active?.profile_id===r.profile_id?'使用中':'回滚到此方案'}}</button>
      </div>
    </article>
    <HistoryPanel v-else-if="tab==='实验历史'" :key="kb" :library="kb"/>
    <BenchmarkPanel v-else-if="tab==='质量评估'" :key="kb" :library="kb" :view="view" @pending="busy=$event"/>
    <BuildPanel v-else-if="tab==='索引构建'" :key="kb" :library="kb" :view="view" :selected="selected"/>
    <UploadTrial v-else-if="tab==='上传实验'" :key="kb" :library="kb" :options="form"
      :fields="fields" @archived="updateBindings" @pending="busy=$event"/>
    <div v-else class="columns">
      <article class="card">
        <h2>方案</h2>
        <select aria-label="选择方案" :value="selected" @change="load(($event.target as HTMLSelectElement).value)">
          <option value="">新建方案</option>
          <option v-for="p in view.profiles" :key="p.id" :value="p.id">{{profileName(view.profiles,p.id)}}</option>
        </select>
        <form @submit.prevent="save">
          <input aria-label="方案名称" v-model.trim="form.name" required maxlength="80">
          <ParameterForm v-if="tab==='检索调试'" :schema="fields.retrieval" v-model="form.retrieval"/>
          <ParameterForm v-else :schema="fields.slicing" v-model="form.slicing"/>
          <div class="line"><button>保存快照</button>
            <button type="button" class="plain" :disabled="dirty||!selected||active?.profile_id===selected"
              @click="publish(selected)">发布在线参数</button></div>
        </form>
      </article>
      <article class="card">
        <h2>{{tab==='检索调试'?'检索实验室':'单页试切'}}</h2>
        <p v-if="!document">当前库没有可读取的已索引年报。请核对资料授权和文档绑定。</p>
        <form v-else @submit.prevent="test">
          <select v-model="document" aria-label="选择年报"><option v-for="d in view.documents"
            :key="d.document_version_id" :value="d.document_version_id">{{d.stock_code}} · {{d.report_year}} 年报</option></select>
          <template v-if="tab==='切分预览'"><label>PDF 页码<input type="number" min="1" required v-model.number="page"></label>
            <small>按方案解析与清洗，最多展示前 30 块，不写入索引。</small></template>
          <input v-else v-model="query" maxlength="512" required placeholder="输入检索问题，例如本期营业收入">
          <button>{{busy?'运行中…':tab==='检索调试'?'运行检索':'预览切分'}}</button>
        </form>
        <ProgressBar v-if="operation" :label="operation"/>
        <template v-if="trace">
          <p>{{trace.elapsed_ms}} ms · 当前方案 · 未调用问答模型</p>
          <details v-for="(rows,stage) in trace.stages" :key="stage" :open="stage==='context'">
            <summary>{{stages[stage]}} · {{rows.length}} 块</summary>
            <div v-for="(r,i) in rows" :key="r.id" class="snippet"><small>#{{i+1}} · 第 {{r.pages.join('、')}} 页</small><p>{{r.text}}</p></div>
          </details>
        </template>
        <template v-if="preview">
          <p>第 {{preview.page}} / {{preview.pages}} 页 · 解析 {{preview.parsed}} → 清洗 {{preview.cleaned}} → 切片 {{preview.count}}</p>
          <img :src="'/api/v1/reports/'+encodeURIComponent(document)+'/pages/'+preview.page" alt="原始年报页">
          <div v-for="(r,i) in preview.samples" :key="i" class="snippet"><small>#{{i+1}} · {{r.kind==='table'?'表格':'正文'}}</small><p>{{r.text}}</p></div>
        </template>
      </article>
    </div>
  </fieldset>
</section>
</template>

<style scoped>
:global(main.rag-main){width:min(1160px,94vw);margin:32px auto}
fieldset{border:0;padding:0;margin:0;min-width:0}
.columns{display:grid;grid-template-columns:minmax(310px,2fr) minmax(0,3fr);gap:18px;align-items:start}
.card{padding:24px;min-width:0}
.studio{font-size:15px;color:#192f4c;line-height:1.6;overflow-wrap:anywhere}
.studio h1{font-size:clamp(26px,3vw,34px);margin:3px 0 0;line-height:1.25;font-weight:750}
.studio>.line small{color:#3265b2;font-size:11px;letter-spacing:2px;font-weight:700}
.studio :deep(h2){font-size:21px;line-height:1.4;margin:0 0 16px;color:#132b4b}
.studio :deep(small){color:#526780;font-size:13px}
.studio :deep(summary){font-size:15px;font-weight:600;color:#254d82}
.studio :deep(label){font-size:13px;font-weight:550;color:#425c78}
.studio :deep(input:not([type=checkbox])),.studio :deep(select){font-size:15px;min-width:0;max-width:100%;font-weight:400}
.studio :deep(label:has(>input[type=checkbox])){display:flex;align-items:center;gap:8px;cursor:pointer}
.studio :deep(input[type=checkbox]){width:18px;height:18px;flex:none;accent-color:#205bd7;margin:0}
.studio :deep(.parameters label:has(>input[type=checkbox])){align-items:flex-start}
.studio :deep(button){font-size:14px;font-weight:600;min-height:40px}
.studio :deep(button:focus-visible){outline:3px solid #5793ef;outline-offset:2px}
.studio .meta{gap:14px;margin:16px 0 6px}
.badge{color:#205698;background:#e2eeff;padding:4px 10px;border-radius:20px;font-weight:600}
.studio .tabs{gap:6px;margin:10px 0 22px;border-bottom:1px solid #ccd9eb}
.studio .tabs button{background:transparent;color:#4c627e;border:0;border-bottom:3px solid transparent;border-radius:0;box-shadow:none;padding:12px 16px;font-size:16px}
.studio .tabs button:hover{background:#e8f0fd}
.studio .tabs button[aria-pressed=true]{color:#1758c1;border-color:currentColor;font-weight:750}
@media(max-width:760px){
 .studio .tabs{display:grid;grid-template-columns:repeat(4,1fr);gap:4px}
 .studio .tabs button{font-size:14px;padding:8px 0;min-width:0}
 .studio :deep(.card){padding:16px}
 .studio :deep(.parameters){gap:10px}
 .studio .meta{gap:8px}
 .studio .columns{grid-template-columns:minmax(0,1fr)}
 .studio :deep(.trial){grid-template-columns:minmax(0,1fr)}
}
.tabs,.meta,.release{display:flex;align-items:center;gap:18px;flex-wrap:wrap;margin:20px 0}
.meta{justify-content:flex-start;color:#526880;font-size:13px}
form{display:grid;gap:18px;margin-top:14px}
.studio :deep(select){font-family:inherit;min-width:0;max-width:100%;border-radius:8px;border:1px solid #c8d7ef;padding:10px;background:white;color:#172a46}
.card :deep(select){width:100%}
details,.snippet,.release{border-top:1px solid #e6ecf7;padding:12px 0}
summary{cursor:pointer;font-weight:600}
.snippet p{white-space:pre-wrap;overflow-wrap:anywhere;margin:5px 0}
img{width:100%;max-height:470px;object-fit:contain}
[role=alert]{color:#ad3228}
@media(max-width:760px){.columns{grid-template-columns:1fr}.line{flex-wrap:wrap}}
</style>
