<script setup lang="ts">
import { ref, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { message, type Models } from '../../shared/api/http'
import { identity } from '../auth/useSession'
import { employees,createEmployee,resetPassword,changeStatus } from './employeeApi'
import { useManagement } from './useManagement'
import AccessEditor from './AccessEditor.vue'
import PageControls from './PageControls.vue'

const {key,busy,error,offset,run} = useManagement()
const {data:rows,error:loadError} = useQuery({queryKey:[...key,'users',offset],queryFn:()=>employees(offset.value)})
const username = ref(''), display = ref(''), password = ref('')
const selected = ref<Models['User']>(), reset = ref<Models['User']>()
watch(offset,()=>{ selected.value=reset.value=undefined; password.value='' })

// 重置与创建共用口令表单，切换目标时清除旧输入。
function target(row?:Models['User']) {
  reset.value=row
  password.value=''
}
async function submit() {
  const row = reset.value
  const done = await run(()=>row ? resetPassword(row.id,password.value) : createEmployee(username.value,display.value,password.value))
  password.value=''
  if (done) { username.value=display.value=''; target() }
}
function toggle(row:Models['User']) {
  if (row.status==='disabled' || confirm('确认停用 '+row.display_name+' 并注销其登录会话？')) void run(()=>changeStatus(row))
}
</script>
<template>
  <section class="card management">
    <h1>员工管理</h1>
    <form @submit.prevent="submit">
      <strong v-if="reset">重置 {{ reset.username }} 的密码</strong>
      <template v-else>
        <input v-model.trim="username" required placeholder="员工账号" maxlength="64" aria-label="员工账号">
        <input v-model.trim="display" required placeholder="显示名称" maxlength="100" aria-label="显示名称">
      </template>
      <input v-model="password" required type="password" autocomplete="new-password" minlength="6" maxlength="256" placeholder="临时密码（至少 6 位）" aria-label="临时密码">
      <button :disabled="busy">{{ reset?'确认重置':'创建员工' }}</button>
      <button v-if="reset" type="button" class="plain" @click="target()">取消</button>
    </form>
    <p v-if="error || loadError" role="alert">{{ error || message(loadError) }}</p>
    <div v-for="row in rows" :key="row.id" class="entry">
      <span>{{ row.display_name }} · {{ row.username }} <small>{{ row.status==='active'?'正常':'已停用' }}</small></span>
      <button v-if="identity?.permissions.includes('access:grant')" class="plain" @click="selected=selected?.id===row.id?undefined:row">角色与授权</button>
      <template v-if="row.id!==identity?.id">
        <button class="plain" :disabled="busy" @click="target(row)">重置密码</button>
        <button class="plain" :disabled="busy" @click="toggle(row)">{{ row.status==='active'?'停用':'启用' }}</button>
      </template>
      <AccessEditor v-if="selected?.id===row.id" :key="row.id" :user="row"/>
    </div>
    <PageControls v-model="offset" :count="rows?.length||0"/>
  </section>
</template>
