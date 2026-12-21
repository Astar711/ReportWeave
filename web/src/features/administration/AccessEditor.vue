<script setup lang="ts">
import { useQuery } from '@tanstack/vue-query'
import { identity } from '../auth/useSession'
import { message, type Models } from '../../shared/api/http'
import { options } from '../knowledge/libraryApi'
import { inspect,setAccess } from './employeeApi'
import { useManagement } from './useManagement'
import PageControls from './PageControls.vue'
const props = defineProps<{user:Models['User']}>()
const {key,busy,error,offset,run} = useManagement()
const roles:Record<Models['Role'],string> = {employee:'普通员工',knowledge_admin:'资料管理员',system_admin:'系统管理员'}
const {data:scope,error:readError} = useQuery({queryKey:[...key,'access',props.user.id],queryFn:()=>inspect(props.user.id)})
const {data:libs,error:libError} = useQuery({queryKey:[...key,'options',offset],queryFn:()=>options(offset.value)})
</script>
<template>
  <section class="inset">
    <p v-if="error || readError || libError" role="alert">{{ error || message(readError || libError) }}</p>
    <template v-if="scope">
      <strong>角色</strong>
      <div v-for="(title,role) in roles" :key="role" class="line">
        <span>{{ title }} · {{ scope.roles.includes(role)?'已分配':'未分配' }}</span>
        <button v-if="identity?.permissions.includes('role:assign')" class="plain" :disabled="busy || identity.id===user.id"
          @click="run(()=>setAccess(user.id,'roles',role,!scope?.roles.includes(role)))">{{ scope.roles.includes(role)?'撤销':'分配' }}</button>
      </div>
      <strong>知识库阅读权</strong>
      <div v-for="lib in libs" :key="lib.id" class="line">
        <span>{{ lib.name }} · {{ scope.knowledge_base_ids.includes(lib.id)?'已授权':'未授权' }}</span>
        <button class="plain" :disabled="busy || identity?.id===user.id"
          @click="run(()=>setAccess(user.id,'grants',lib.id,!scope?.knowledge_base_ids.includes(lib.id)))">{{ scope.knowledge_base_ids.includes(lib.id)?'撤销':'授权' }}</button>
      </div>
      <PageControls v-model="offset" :count="libs?.length||0"/>
    </template>
  </section>
</template>
