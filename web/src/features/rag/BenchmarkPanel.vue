<script setup lang="ts">
import ProgressBar from './ProgressBar.vue'
import {profileName} from './display'
import {computed, onMounted, ref, watch} from 'vue'
import {message} from '../../shared/api/http'
import {bank,evaluate,type Benchmark,type LibraryState,type Values} from './api'

const props=defineProps<{library:string;view:LibraryState}>()
const emit=defineEmits<{pending:[boolean]}>()
const data=ref<Awaited<ReturnType<typeof bank>>>(), result=ref<Benchmark>()
const error=ref(''), pending=ref(false), split=ref('dev'), kind=ref(''), k=ref(5), page=ref(1), size=ref(10)
const chosen=ref(['bm25','hybrid']), stage=ref('context')
const names:Record<string,string>={bm25:'关键词',dense:'向量',hybrid:'混合',rrf:'融合',rerank:'精排',context:'最终证据'}
const types:Record<string,string>={single:'单事实',text:'文本',calc:'计算',cross:'跨报告',multi:'多事实',analysis:'分析',chart:'图表',table:'表格'}
const plans=computed(()=>[
  ...['bm25','dense','hybrid'].map(mode=>({id:mode,name:names[mode]+' · 默认',config:{mode} as Values})),
  ...props.view.profiles.map(p=>({id:p.id,name:profileName(props.view.profiles,p.id),config:p.config.retrieval}))
])
const selected=computed(()=>plans.value.filter(p=>chosen.value.includes(p.id)))
const maxK=computed(()=>Math.min(20,...selected.value.map(p=>Number(p.config.result_limit??20))))
const available=computed(()=>data.value?.cases.filter(c=>c.split===split.value)||[])
const kinds=computed(()=>Array.from(new Set(available.value.map(c=>c.kind))))
const cases=computed(()=>available.value.filter(c=>!kind.value||kind.value===c.kind))
const batch=computed(()=>cases.value.slice((page.value-1)*size.value,page.value*size.value))
const stages=computed(()=>Object.keys(names).filter(s=>result.value?.results.some(r=>s in r.summary.stages)))
const percent=(n:number)=> (n*100).toFixed(1)+'%'
const latency=(n:number|null)=>n===null?'—':n.toFixed(1)
watch(split,()=>kind.value='')
watch([kind,split,size],()=>page.value=1)
watch([chosen,k,kind,split,size,page],()=>{result.value=undefined;error.value='';stage.value='context'},{deep:true})
onMounted(async()=>{
  try{data.value=await bank(props.library)}catch(e){error.value=message(e)}
})
async function run(){
  pending.value=true;emit('pending',true);error.value='';result.value=undefined;stage.value='context'
  try{
    // 评估接口以显示名为键，重名时保留每个方案。
    const used=new Set<string>()
    const strategies=Object.fromEntries(selected.value.map(p=>{
      let name=p.name
      for(let i=2;used.has(name);i++)name=p.name+'（'+i+'）'
      used.add(name)
      return [name,{...p.config,result_limit:p.config.result_limit??k.value}]
    }))
    result.value=await evaluate(props.library,props.view.index_version,data.value!.dataset,
      batch.value.map(c=>c.id),strategies,k.value)
  }catch(e){error.value=message(e)}
  finally{pending.value=false;emit('pending',false)}
}
function download(){
  const url=URL.createObjectURL(new Blob([JSON.stringify(result.value,null,2)],{type:'application/json'}))
  const link=document.createElement('a')
  link.href=url;link.download='retrieval-'+Date.now()+'.json'
  link.click();setTimeout(()=>URL.revokeObjectURL(url),1000)
}
</script>

<template>
<article class="card">
  <h2>检索质量评估</h2>
  <p>V2 标注集 · 仅评估当前库原件匹配的单轮题。每份报告取前 K 块，按题平均。仅运行检索。</p>
  <p v-if="error" role="alert">{{error}}</p>
  <template v-if="data">
    <div class="controls">
      <label>数据集 <select v-model="split"><option value="dev">开发集</option><option value="holdout">留出集</option></select></label>
      <label>题型 <select v-model="kind"><option value="">全部题型</option>
        <option v-for="t in kinds" :key="t" :value="t">{{types[t]||t}}</option></select></label>
      <label>每批 <select v-model="size"><option v-for="n in [5,10,20,30]" :key="n" :value="n">{{n}} 题</option></select></label>
      <label>K <select v-model="k"><option v-for="n in 20" :key="n" :value="n">{{n}}</option></select></label>
    </div>
    <p v-if="!batch.length">此划分没有可用标注题，请核对原件版本和资料授权。</p>
    <template v-else>
      <div class="controls">
        <button class="plain" :disabled="page===1" @click="page--">上一批</button>
        <span>第 {{(page-1)*size+1}}–{{(page-1)*size+batch.length}} 题，共 {{cases.length}} 题</span>
        <button class="plain" :disabled="page*size>=cases.length" @click="page++">下一批</button>
      </div>
      <p>选择 1–3 个方案，使用相同的在线索引。默认方案均启用 BGE 精排。</p>
      <div class="controls"><label v-for="p in plans" :key="p.id">
        <input type="checkbox" v-model="chosen" :value="p.id" :disabled="chosen.length>=3&&!chosen.includes(p.id)"> {{p.name}}
      </label></div>
      <p v-if="k>maxK">已选方案最多返回 {{maxK}} 块，请调低 K。</p>
      <button :disabled="pending||!chosen.length||k>maxK" @click="run">{{pending?'评估中…':'运行本批评估'}}</button>
      <ProgressBar v-if="pending" :label="'正在评估 '+batch.length+' 道题 · '+chosen.length+' 个方案'"/>
    </template>
  </template>
  <template v-if="result">
    <div class="controls"><h3>Top {{result.k}}</h3>
      <select v-model="stage" aria-label="评分阶段"><option v-for="s in stages" :key="s" :value="s">{{names[s]}}</option></select>
      <button class="plain" @click="download">导出 JSON</button>
    </div>
    <div class="scroll"><table><thead><tr><th>方案</th><th>Recall</th><th>MRR</th><th>nDCG</th><th>全部命中</th><th>P50 / P95 (ms)</th><th>失败</th></tr></thead>
      <tbody><tr v-for="r in result.results" :key="r.name"><td>{{r.name}}</td>
        <template v-if="r.summary.stages[stage]">
          <td>{{percent(r.summary.stages[stage].recall)}}</td><td>{{r.summary.stages[stage].mrr.toFixed(3)}}</td>
          <td>{{r.summary.stages[stage].ndcg.toFixed(3)}}</td><td>{{percent(r.summary.stages[stage].complete)}}</td>
        </template><td v-else colspan="4">未运行此阶段</td>
        <td>{{latency(r.summary.p50_ms)}} / {{latency(r.summary.p95_ms)}}</td><td>{{r.summary.failed}} / {{r.summary.total}}</td>
      </tr></tbody></table></div>
    <p>失败按零计入质量指标。耗时统计成功题的完整检索过程。nDCG 按切片相关性计算，未标出有效切片时计零。</p>
    <details v-for="(q,i) in result.results[0].rows" :key="q.id">
      <summary>第 {{(page-1)*size+i+1}} 题 · {{q.question}}</summary>
      <p v-for="r in result.results" :key="r.name">{{r.name}} ·
        <span v-if="r.rows[i].failed">执行失败</span>
        <span v-else-if="!r.rows[i].stages[stage]">未运行此阶段</span>
        <span v-else>召回 {{percent(r.rows[i].stages[stage].recall)}} · 事实排名 {{Object.values(r.rows[i].stages[stage].ranks).map(n=>n??'未命中').join('、')}} · {{latency(r.rows[i].ms)}} ms</span>
        <span v-if="r.rows[i].no_evidence.length"> · 部分报告没有匹配标注的切片</span>
      </p>
    </details>
  </template>
</article>
</template>

<style scoped>
article{padding:24px;min-width:0}
.controls{display:flex;flex-wrap:wrap;gap:16px;align-items:center;margin:16px 0}
.scroll{overflow:auto}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
td,th,details{padding:12px 8px;border-bottom:1px solid #dce5ed;text-align:left;white-space:nowrap}
details{white-space:normal}
summary{cursor:pointer}
[role=alert]{color:#a73526}
</style>
