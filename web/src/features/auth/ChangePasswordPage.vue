<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { change, me } from './authenticationApi'
import { clearSession, identity } from './useSession'
import { ApiError, message } from '../../shared/api/http'

const router = useRouter()
const old = ref(''), password = ref(''), error = ref(''), busy = ref(false)
async function submit() {
  if (busy.value) return
  busy.value = true
  try {
    await change({ old_password: old.value, password: password.value })
    clearSession()
    await router.replace('/login?reason=changed')
  } catch (e) {
    error.value = message(e)
    if (e instanceof ApiError && e.status === 401) {
      try {
        await me()
      } catch (auth) {
        if (auth instanceof ApiError && auth.status === 401) {
          clearSession()
          await router.replace('/login')
        }
      }
    }
  }
  finally { busy.value = false }
}
</script>
<template>
  <form class="card auth" @submit.prevent="submit">
    <small>{{ identity ? '账号安全' : '首次登录，请先更换临时密码' }}</small>
    <h1>修改密码</h1>
    <label>当前密码<input type="password" v-model="old" autocomplete="current-password" required></label>
    <label>新密码（至少 6 位，可用纯数字）<input type="password" v-model="password" minlength="6" maxlength="256" autocomplete="new-password" required></label>
    <p v-if="error" role="alert">{{ error }}</p>
    <button :disabled="busy">保存并重新登录</button>
    <RouterLink v-if="identity" to="/chat">返回工作台</RouterLink>
  </form>
</template>
