<script setup lang="ts">
import { ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { message,type Models } from '../../shared/api/http'
import { useManagement } from '../administration/useManagement'
import PageControls from '../administration/PageControls.vue'
import { bindings,bind } from './libraryApi'
const props=defineProps<{library:Models['LibraryDetail']}>()
const {key,busy,error,offset,run}=useManagement()
const version=ref('')
const {data:versions,error:loadError}=useQuery({queryKey:[...key,'versions',props.library.id,offset],
  queryFn:()=>bindings(props.library.id,offset.value)})
async function link() {
  if (version.value && await run(()=>bind(props.library.id,version.value,true))) version.value=''
}
function unlink(id:string) {
  if (confirm('仅解除本库关联，保留年报原件和索引。确认移除？')) void run(()=>bind(props.library.id,id,false))
}
</script>
<template>
  <section class="inset">
    <form v-if="library.status==='active'" @submit.prevent="link">
      <input required v-model.trim="version" placeholder="已登记年报的版本 ID" aria-label="年报版本 ID">
      <button :disabled="busy">关联版本</button>
    </form>
    <p v-if="error || loadError" role="alert">{{ error || message(loadError) }}</p>
    <p v-if="versions?.length===0">本页暂无关联年报</p>
    <div v-for="item in versions" :key="item" class="line">
      <span>{{ item }}</span>
      <button v-if="library.status==='active'" class="plain" :disabled="busy" @click="unlink(item)">移除</button>
    </div>
    <PageControls v-model="offset" :count="versions?.length||0"/>
  </section>
</template>
