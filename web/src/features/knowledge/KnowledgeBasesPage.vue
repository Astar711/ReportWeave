<script setup lang="ts">
import { ref,watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { identity } from '../auth/useSession'
import { message,type Models } from '../../shared/api/http'
import { useManagement } from '../administration/useManagement'
import PageControls from '../administration/PageControls.vue'
import DocumentBindings from './DocumentBindings.vue'
import { catalog,saveLibrary,archive } from './libraryApi'

const {key,busy,error,offset,run} = useManagement()
const {data:rows,error:loadError} = useQuery({queryKey:[...key,'catalog',offset],queryFn:()=>catalog(offset.value)})
const id=ref(''), name=ref(''), description=ref(''), expanded=ref('')
function edit(row?:Models['LibraryDetail']) {
  id.value=row?.id||''
  name.value=row?.name||''
  description.value=row?.description||''
}
watch(offset,()=>{ edit(); expanded.value='' })
async function save() {
  if (await run(()=>saveLibrary(id.value,name.value,description.value))) edit()
}
async function retire(row:Models['LibraryDetail']) {
  if (confirm('归档后员工将无法通过此库读取资料。确认归档 '+row.name+'？')
    && await run(()=>archive(row.id))) edit()
}
</script>
<template>
  <section class="card management">
    <h1>知识库管理</h1>
    <form v-if="identity?.permissions.includes(id?'knowledge:update':'knowledge:create')" @submit.prevent="save">
      <input v-model.trim="name" required maxlength="150" placeholder="知识库名称" aria-label="知识库名称">
      <input v-model.trim="description" maxlength="2000" placeholder="说明（可选）" aria-label="说明">
      <button :disabled="busy">{{ id?'保存修改':'创建知识库' }}</button>
      <button v-if="id" type="button" class="plain" @click="edit()">取消</button>
    </form>
    <p v-if="error || loadError" role="alert">{{ error || message(loadError) }}</p>
    <div v-for="row in rows" :key="row.id" class="entry">
      <span>{{ row.name }} <small>{{ row.status==='active'?'使用中':'已归档' }}</small><br>{{ row.description }}</span>
      <button class="plain" @click="expanded=expanded===row.id?'':row.id">关联年报</button>
      <template v-if="row.status==='active'">
        <button v-if="identity?.permissions.includes('knowledge:update')" class="plain" :disabled="busy" @click="edit(row)">编辑</button>
        <button v-if="identity?.permissions.includes('knowledge:archive')" class="plain" :disabled="busy" @click="retire(row)">归档</button>
      </template>
      <DocumentBindings v-if="expanded===row.id" :library="row"/>
    </div>
    <PageControls v-model="offset" :count="rows?.length||0"/>
  </section>
</template>
