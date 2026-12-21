<script setup lang="ts">
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { login } from './authenticationApi'
import { clearSession } from './useSession'
import { message } from '../../shared/api/http'

const router = useRouter()
const reason = useRoute().query.reason
const username = ref(''), password = ref(''), busy = ref(false)
const error = ref(reason === 'network' ? '服务连接失败，请检查后端是否已启动' : '')
async function submit() {
  if (busy.value) return
  busy.value = true
  try {
    clearSession()
    const result = await login({ username: username.value, password: password.value })
    await router.replace(result.must_change_password ? '/change-password' : '/chat')
  } catch (e) { error.value = message(e) }
  finally { password.value = ''; busy.value = false }
}
</script>
<template>
  <form class="card auth" @submit.prevent="submit">
    <small>企业知识库</small><h1>登录年报工作台</h1>
    <p v-if="reason === 'changed'">密码已更新，请重新登录。</p>
    <label>员工账号<input v-model="username" autocomplete="username" required maxlength="64"></label>
    <label>密码<input v-model="password" type="password" autocomplete="current-password" required maxlength="256"></label>
    <p v-if="error" role="alert">{{ error }}</p>
    <button :disabled="busy">{{ busy ? '登录中…' : '登录' }}</button>
  </form>
</template>
