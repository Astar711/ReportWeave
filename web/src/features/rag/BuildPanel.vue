<script setup lang="ts">
import ProgressBar from './ProgressBar.vue'
import {profileName,labels as fields,describe} from './display'
import {computed,onMounted,onUnmounted,ref} from 'vue'
import {message} from '../../shared/api/http'
import {change,pointers,type Pointers,builds,enqueue,cancelBuild,type Build,type LibraryState} from './api'

const props=defineProps<{library:string;view:LibraryState;selected:string}>()
const profile=ref(props.selected||props.view.profiles[0]?.id||'')
const snapshot=computed(()=>props.view.profiles.find(p=>p.id===profile.value))
const rows=ref<Build[]>([]), busy=ref(false), error=ref('')
const pointer=ref<Pointers>(), notice=ref('')
function buildName(version:string){
  const row=rows.value.find(r=>r.version===version)
  return row?profileName(props.view.profiles,row.profile)+' · '+new Date(row.created_at).toLocaleString():'上一启动版本'
}
const operationLabel=ref('')
async function manage(operation:string,target:string){
  const title=buildName(target)
  const expected=pointer.value!.current
  await refresh(async()=>{
    notice.value=''
    if(operation==='retire'){
      const preview=await change(props.library,'inspect',target,expected)
      if(!confirm('永久回收 '+title+' 的索引及 '+preview.files+' 份独立切片？'))return
    }else if(!confirm('切换全局启动索引至 '+title+'？重启服务后生效。'))return
    operationLabel.value=operation==='retire'?'正在回收索引':'正在校验并切换启动索引'
    const result=await change(props.library,operation,target,expected)
    notice.value=result.restart?'启动指针已更新。请重启服务使其生效。':'版本已回收'
  })
}
const labels:Record<string,string>={
  queued:'等待工作进程',running:'构建中',staged:'写入清单',ready:'候选就绪',
  cancelled:'已取消',failed:'构建失败',retiring:'回收中',retired:'已回收'
}
let timer:ReturnType<typeof setTimeout>|undefined
let disposed=false
async function refresh(action?:()=>Promise<unknown>){
  if(busy.value||disposed)return
  clearTimeout(timer)
  busy.value=true
  error.value=''
  try{
    if(action)await action()
    rows.value=await builds(props.library)
    if(props.view.can_manage_index)pointer.value=await pointers(props.library)
    if(!disposed&&rows.value.some(r=>['queued','running','staged','retiring'].includes(r.status)))
      timer=setTimeout(()=>refresh(),5000)
  }catch(e){error.value=message(e)}
  finally{operationLabel.value='';busy.value=false}
}
function start(){
  if(confirm('按选中快照重新切分本库已绑定年报，并构建完整候选索引？构建不会自动切换线上服务。'))
    refresh(()=>enqueue(props.library,profile.value))
}
function cancel(key:string){
  if(confirm('取消本次构建？已完成的步骤可能需要稍后回收。'))
    refresh(()=>cancelBuild(props.library,key))
}
onMounted(()=>refresh())
onUnmounted(()=>{disposed=true;clearTimeout(timer)})
</script>

<template>
<article class="card">
  <h2>持久化构建</h2>
  <p>仅重新切分本库已绑定的年报，其他文档沿用原切片。共享文档的变更在全局切换后生效。</p>
  <div class="actions">
    <select v-model="profile" aria-label="构建快照" :disabled="busy">
      <option v-for="p in view.profiles" :key="p.id" :value="p.id">{{profileName(view.profiles,p.id)}}</option>
    </select>
    <button :disabled="busy||!snapshot||!view.bound_count" @click="start">提交构建</button>
    <button class="plain" :disabled="busy" @click="refresh()">刷新</button>
  </div>
  <p v-if="!snapshot">请先在切分预览中保存方案。</p>
  <details v-else><summary>查看已保存的离线参数</summary><p v-for="(v,k) in snapshot.config.slicing" :key="k">{{fields[k]||k}} · {{describe(v)}}</p></details>
  <p role="alert" v-if="error">{{error}}</p>

  <ProgressBar v-if="operationLabel" :label="operationLabel"/>
  <p v-if="notice" role="status">{{notice}}</p>
  <div v-if="pointer" class="actions">{{pointer.current===view.index_version?'启动版本与线上一致':'启动版本已变更，重启后生效'}}
    <button v-if="pointer.previous" :disabled="busy" class="plain" @click="manage('rollback',pointer.previous)">回退启动版本</button>
  </div>
  <p v-if="!rows.length&&!error&&!busy">暂无构建记录</p>
  <section v-for="r in rows" :key="r.version">
    <div class="actions">
      <strong>{{r.version===view.index_version?'服务使用中':labels[r.status]}}</strong>
      <small>{{new Date(r.created_at).toLocaleString()}} · 已切分 {{r.progress}} / {{r.total}} 份</small>
      <button v-if="['queued','running'].includes(r.status)" :disabled="busy" class="plain" @click="cancel(r.version)">取消</button>
    </div>
    <strong>{{profileName(view.profiles,r.profile)}}</strong>
    <small v-if="pointer?.current===r.version"> · 下次启动使用</small>
    <ProgressBar v-if="r.status==='running'&&r.progress<r.total" label="年报切分" :value="r.progress" :total="r.total"/>
    <ProgressBar v-else-if="['queued','running','staged','retiring'].includes(r.status)" :label="r.status==='running'?'正在建立索引':labels[r.status]"/>
    <p v-if="r.status==='failed'">请核对工作进程日志，修复后重新提交。</p>

    <div v-if="pointer" class="actions">
      <button v-if="r.status==='ready'&&r.base===pointer.current&&r.version!==pointer.current" :disabled="busy" @click="manage('activate',r.version)">设为启动版本</button>
      <button v-if="['failed','cancelled','ready','retiring'].includes(r.status)&&![pointer.current,pointer.previous,view.index_version].includes(r.version)"
        :disabled="busy" class="plain" @click="manage('retire',r.version)">预检回收</button>
    </div>
  </section>
</article>
</template>

<style scoped>
article{padding:24px;overflow-wrap:anywhere}
.actions{display:flex;gap:14px;align-items:center;flex-wrap:wrap;margin:16px 0}
section{border-top:1px solid #dae4ed;margin-top:18px}
summary{cursor:pointer}
small{color:#51687c}
code,pre{white-space:pre-wrap}
[role=alert]{color:#a73526}
</style>
