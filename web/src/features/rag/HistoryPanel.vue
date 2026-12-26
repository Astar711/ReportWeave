<script setup lang="ts">
import {describe} from './display'
import {ref,onMounted} from 'vue'
import {history,past,type Past} from './api'
import {message} from '../../shared/api/http'
const props=defineProps<{library:string}>()
const rows=ref<Past[]>([]), error=ref(''), busy=ref(false), detail=ref<Awaited<ReturnType<typeof past>>['result']>(), selected=ref('')
async function run(key='',mode='view'){
  if(busy.value)return
  if(mode==='delete'&&!confirm('删除这条个人实验记录？'))return
  busy.value=true;error.value='';detail.value=undefined;selected.value=''
  try{
    if(!key||mode==='delete'){
      if(key)await past(props.library,key,true)
      rows.value=await history(props.library)
    }else{
      const data=await past(props.library,key)
      if(mode==='export'){
        const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}))
        const a=document.createElement('a')
        a.href=url;a.download='experiment-'+Date.now()+'.json';a.click()
        setTimeout(()=>URL.revokeObjectURL(url),1000)
      }else{selected.value=key;detail.value=data.result}
    }
  }catch(e){error.value=message(e)}
  finally{busy.value=false}
}
onMounted(()=>run())
</script>
<template>
<article class="card">
  <h2>个人实验历史</h2>
  <p>质量评估自动保存。上传实验仅在勾选保存后记录，导出内容可能含原文片段。</p>
  <p role="alert" v-if="error">{{error}}</p>
  <p v-else-if="!rows.length&&!busy">暂无记录</p>
  <section v-for="row in rows" :key="row.id">
    <div><strong>{{row.kind==='upload'?'上传实验':'质量评估'}}</strong>
      <small>{{new Date(row.created).toLocaleString()}}</small>
      <button :disabled="busy" @click="run(row.id)">查看详情</button>
      <button class="plain" :disabled="busy" @click="run(row.id,'export')">导出</button>
      <button class="plain" :disabled="busy" @click="run(row.id,'delete')">删除</button>
    </div>
    <div v-if="selected===row.id&&detail" class="history-detail">
      <template v-if="'pages' in detail">
        <p>{{detail.pages}} 页 · 解析 {{detail.parsed}} 块 · 清洗后 {{detail.cleaned}} 块</p>
        <details><summary>切片样本</summary><p v-for="(s,i) in detail.samples" :key="i">{{s.text}}</p></details>
        <details v-for="(r,i) in detail.rows" :key="i"><summary>{{r.query}} · {{describe(r.mode)}} · {{r.elapsed_ms}} ms</summary>
          <p v-for="hit in r.hits" :key="hit.id">第 {{hit.pages.join('、')}} 页 · {{hit.text}}</p>
        </details>
      </template>
      <template v-else>
        <p v-for="(r,i) in detail.results" :key="i">{{r.name.replace(/ · [a-f0-9]{8}$/i,'')}} · 共 {{r.summary.total}} 题 · 失败 {{r.summary.failed}} 题 · 召回率 {{r.summary.stages.context?(r.summary.stages.context.recall*100).toFixed(1)+'%':'未运行'}}</p>
      </template>
      <small>完整参数和原始数据可通过导出查看。</small>
    </div>
  </section>
</article>
</template>
<style scoped>
article{padding:24px}section{padding:14px 0;border-top:1px solid #dae4ed}
div{display:flex;gap:12px;align-items:center;flex-wrap:wrap}small{margin-right:auto}
.history-detail{display:block;max-height:420px;overflow:auto;white-space:pre-wrap;background:#f5f8fc;padding:16px;overflow-wrap:anywhere}
</style>