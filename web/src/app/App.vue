<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { logout } from '../features/auth/authenticationApi'
import { clearSession, identity, restore, viewGeneration } from '../features/auth/useSession'
import { ApiError, message } from '../shared/api/http'

import { redirectFor } from '../features/auth/pageAccess'
const router = useRouter()
const error = ref('')
// 只在重新聚焦时复核，不定时轮询。切换账号后不沿用其他员工的深链接。
async function recheck() {
  const previous = identity.value
  if (!previous) return
  try {
    const current = await restore()
    const name = redirectFor(String(router.currentRoute.value.name),current.permissions)
    if (previous.id!==current.id) await router.replace('/chat')
    else if (name) await router.replace({name})
  } catch (e) {
    if (identity.value !== previous) return
    clearSession()
    await router.replace(e instanceof ApiError && e.status===403?'/change-password':'/login')
  }
}
for (const event of ['focus','management-denied']) {
  onMounted(()=>window.addEventListener(event,recheck))
  onUnmounted(()=>window.removeEventListener(event,recheck))
}
async function leave() {
  try { await logout() }
  catch (e) {
    if (!(e instanceof ApiError && e.status === 401)) { error.value = message(e); return }
  }
  error.value = ''
  clearSession()
  await router.replace('/login')
}
</script>

<template>
  <header>
    <strong><i>R</i> ReportWeave</strong>
    <nav v-if="identity || $route.name === 'change'">
      <span>{{ identity?.display_name }}</span>
      <RouterLink v-if="identity?.permissions.includes('chat:ask')" to="/chat">问答</RouterLink>
      <RouterLink v-if="identity?.permissions.includes('user:manage')" to="/employees">员工管理</RouterLink>
      <RouterLink v-if="identity?.permissions.includes('document:manage')" to="/libraries">知识库管理</RouterLink>
      <RouterLink v-if="identity?.permissions.includes('document:manage')" to="/rag">RAG 工作台</RouterLink>
      <RouterLink v-if="$route.name !== 'change'" to="/change-password">修改密码</RouterLink>
      <button class="plain" @click="leave">退出</button>
    </nav>
  </header>
  <main :class="{ 'workbench-main': $route.name === 'chat', 'rag-main': $route.name === 'rag' }">
    <p v-if="error" role="alert">{{ error }}</p>
    <RouterView v-if="identity || ['login','change'].includes(String($route.name))" :key="$route.path+viewGeneration" />
  </main>
</template>
