<script setup lang="ts">
import ProgressBar from './ProgressBar.vue'
import { computed, ref, watch } from 'vue'
import { message } from '../../shared/api/http'
import { experiment, type Options, type Schema, type Trial } from './api'
import ParameterForm from './ParameterForm.vue'

const props=defineProps<{library:string;options:Options;fields:{slicing:Schema;retrieval:Schema}}>()
const emit=defineEmits<{pending:[boolean];archived:[]}>()
const extra=ref<File>(),remember=ref(false),notice=ref('')
const file=ref<File>(), code=ref(''), year=ref(new Date().getFullYear()-1)
const index=ref('hnsw'), questions=ref(''), modes=ref(['bm25','dense','hybrid'])
const labels:Record<string,string>={bm25:'关键词',dense:'向量',hybrid:'混合'}
const snapshot=ref<object>()
const operation=ref('')
const result=ref<Trial>(), error=ref(''), running=ref(false)
const queries=computed(()=>questions.value.split(/\r?\n/).map(q=>q.trim()).filter(Boolean))
watch([extra,file,code,year,index,questions,modes,()=>props.options],()=>{
  notice.value='';result.value=undefined;error.value=''
},{deep:true})
async function start(archive=false){
  if(props.options.slicing.parser==='mineru'&&!extra.value){error.value='请选择对应的 MinerU JSON';return}
  if(archive&&!confirm('正式归档并绑定到当前知识库？需构建和切换索引后才能检索。'))return
  if(!file.value||running.value)return
  if(file.value.size>32*1024*1024){error.value='文件超过 32 MiB';return}
  const plan={identity:{stock_code:code.value,report_year:year.value,report_type:'annual_report_full'},
    slicing:props.options.slicing,retrieval:props.options.retrieval,index:index.value,
    queries:queries.value,modes:modes.value}
  operation.value=archive?'正在归档并绑定年报':queries.value.length?'正在解析年报、构建临时索引并运行对照':'正在解析、清洗并切分年报'
  running.value=true;emit('pending',true);error.value='';result.value=undefined
  try{
    notice.value=''
    const data=await experiment(props.library,file.value,plan,props.options.slicing.parser==='mineru'?extra.value:undefined,remember.value,archive)
    if(archive){notice.value='已归档并绑定。请保存切分方案并提交索引构建。';emit('archived');return}
    result.value=data
    snapshot.value=JSON.parse(JSON.stringify(plan))
  }
  catch(e){error.value=message(e)}
  finally{running.value=false;emit('pending',false)}
}
function download(){
  if(!result.value)return
  const payload=JSON.stringify({plan:snapshot.value,result:result.value},null,2)
  const url=URL.createObjectURL(new Blob([payload],{type:'application/json'}))
  const link=document.createElement('a')
  link.href=url
  link.download='rag-'+Date.now()+'.json'
  link.click()
  setTimeout(()=>URL.revokeObjectURL(url),1000)
}
</script>

<template>
<form class="trial" @submit.prevent="start()">
  <article class="card">
    <h2>年报全文实验</h2>
    <p>默认临时实验。选择正式入库会核验原件、归档并绑定。支持 32 MiB、600 页以内的文本 PDF。</p>
    <input aria-label="年报 PDF" required type="file" accept=".pdf,application/pdf"
      @change="file=($event.target as HTMLInputElement).files?.[0]">
    <div class="pair">
      <label>证券代码<input required pattern="[0-9]{6}" placeholder="六位代码" v-model="code"></label>
      <label>年报年度<input required type="number" min="1000" max="9999" v-model.number="year"></label>
    </div>
    <label v-if="options.slicing.parser==='mineru'">MinerU Content List V1
      <input type="file" accept=".json" @change="extra=($event.target as HTMLInputElement).files?.[0]"></label>
    <details open><summary>解析、清洗与切分</summary>
      <ParameterForm :schema="Object.fromEntries(Object.entries(fields.slicing).filter(([k])=>k!=='vector_index'))" v-model="options.slicing"/>
    </details>
    <details><summary>检索参数</summary>
      <ParameterForm :schema="Object.fromEntries(Object.entries(fields.retrieval).filter(([k])=>k!=='mode'))"
        v-model="options.retrieval"/>
    </details>
  </article>
  <article class="card">
    <h2>对照实验</h2>
    <label>问题集 · 每行一个，最多 10 个
      <textarea rows="4" v-model="questions" placeholder="留空仅预览全文切分，无需构建索引"></textarea>
    </label>
    <template v-if="queries.length">
      <label>向量索引<select v-model="index"><option value="hnsw">HNSW 近似检索</option>
        <option value="exact">精确检索</option></select></label>
      <div class="pair"><label v-for="(name,k) in labels" :key="k">
        <input type="checkbox" :value="k" v-model="modes"> {{name}}</label></div>
    </template>
    <button :disabled="running||queries.length>10||!!queries.length&&!modes.length">
      {{running?'处理中…':queries.length?'构建临时索引并运行对照':'预览全文切分'}}</button>
    <label><input type="checkbox" v-model="remember"> 保存本次实验和原文片段至个人历史</label>
    <button type="button" class="plain" :disabled="!file||!code||running" @click="($event.currentTarget as HTMLButtonElement).form?.reportValidity() && start(true)">正式入库</button>
    <ProgressBar v-if="running" :label="operation"/>
    <p role="status" v-if="notice">{{notice}}</p>
    <p role="alert" v-if="error">{{error}}</p>
    <template v-if="result">
      <button type="button" class="plain" @click="download">导出配置和结果 JSON（含原文片段）</button>
      <p>{{result.pages}} 页 · 解析 {{result.parsed}} 块 · 清洗后 {{result.cleaned}} 块</p>
      <p>正文 {{result.stats.text_chunks}} 块 · 表格 {{result.stats.table_chunks}} 块</p>
      <details><summary>切片样本 · 前 {{result.samples.length}} 块</summary>
        <p v-for="(s,i) in result.samples" :key="i">{{i+1}} · {{s.text}}</p>
      </details>
      <p v-if="result.rows">建索引 {{result.build_ms}} ms · 已回收临时索引</p>
      <details v-for="(r,i) in result.rows" :key="i">
        <summary>{{r.query}} · {{labels[r.mode]}} · {{r.elapsed_ms}} ms · {{r.hits.length}} 块</summary>
        <p v-for="(hit,j) in r.hits" :key="hit.id">#{{j+1}} 第 {{hit.pages.join('、')}} 页 · {{hit.text}}</p>
      </details>
    </template>
  </article>
</form>
</template>

<style scoped>
.trial{display:grid;grid-template-columns:minmax(280px,2fr) minmax(0,3fr);gap:18px;align-items:start}
article{padding:22px;display:grid;gap:14px;min-width:0;overflow-wrap:anywhere}
.pair{display:flex;gap:12px;flex-wrap:wrap}
input:not([type=checkbox]),textarea,select{display:block;width:100%;box-sizing:border-box;margin-top:6px}
textarea{padding:10px;border:1px solid #bccbd5;border-radius:8px;font:inherit}
summary{cursor:pointer;padding:8px 0}
p{white-space:pre-wrap;margin:6px 0;line-height:1.6}
@media(max-width:850px){.trial{grid-template-columns:1fr}}
</style>
