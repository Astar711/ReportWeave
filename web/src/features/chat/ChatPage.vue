<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useQueryClient } from '@tanstack/vue-query'
import { clearSession, identity, restore, discardView } from '../auth/useSession'
import { createConversation } from '../conversation/conversationApi'
import { useMessageHistory } from '../conversation/useMessageHistory'
import { ApiError, message } from '../../shared/api/http'
import { findLatestJob, requestCancellation, submitJob, type JobSnapshot } from './jobApi'
import { isJobActive, labels, useJobProgress } from './jobProgress'
import { useWorkbench } from '../../stores/workbench'
import WorkbenchLayout from '../../layouts/WorkbenchLayout.vue'
import ConversationList from '../conversation/ConversationList.vue'
import EvidencePanel from '../evidence/EvidencePanel.vue'
import MessageList from './MessageList.vue'
import ExecutionTimeline from './ExecutionTimeline.vue'
import QuestionInput from './QuestionInput.vue'

const router = useRouter(), queries = useQueryClient()
const conversation = String(useRoute().params.id || '')
const user = identity.value!.id
const submittedHere = ref(false)
const manager = useJobProgress(), ui = useWorkbench()
const {history, turns, accept} = useMessageHistory(user,conversation)
const {isPending,fetchNextPage,isFetchingNextPage,hasNextPage} = history
const error = ref(''), loading = ref(!!conversation), creating = ref(false), cancelling = ref(false)
const pending = computed(() => ui.pending[conversation])
const running = computed(() => isJobActive(manager.task))
const question = computed({
  get: () => ui.drafts[conversation] || '',
  set: value => { ui.drafts[conversation] = value },
})
const state = computed(() => {
  const status = manager.task?.status
  const value = running.value && status !== 'cancelling' && manager.progress.stage ? manager.progress.stage : status
  return value ? labels[value] || value : ''
})
let disposed = false
onUnmounted(() => {
  disposed = true
  manager.detach()
  ui.selection = undefined
})

// 仅重新核查发生拒绝的当前会话。身份切换时所有旧响应作废。
async function handle(e:unknown) {
  if (disposed) return
  error.value = message(e)
  if (!(e instanceof ApiError)) return
  if (e.status === 401) {
    clearSession()
    await router.replace('/login')
  } else if (e.status === 403) {
    ui.selection = undefined
    manager.clear()
    try {
      if (!(await restore()).permissions.includes('chat:ask')) await router.replace('/denied')
    } catch { clearSession(); await router.replace('/login') }
  }
}
watch(history.error, e => { if (e) void handle(e) })

// 详情已重新鉴权，只合并当前轮次，不重载历史。
async function observe(task:JobSnapshot) {
  if (disposed || task.conversation_id !== conversation) return
  try {
    await manager.observeJob(task)
    const latest = manager.task
    if (disposed || latest?.task_id !== task.task_id || !latest.result) return
    accept({...latest.result, question:latest.question || ''})
    await queries.invalidateQueries({queryKey:['conversations',user]})
  } catch (e) {
    // 已订阅任务变为不可见时复核范围。首次查询没有任务的 404 在 recover 内单独处理。
    if (!disposed && e instanceof ApiError && e.status===404) {
      ui.selection=undefined
      try { await restore() } catch (err) { await handle(err) }
    } else await handle(e)
  }
}

async function recover() {
  if (!conversation || disposed) return
  loading.value = true
  try {
    const task = await findLatestJob(conversation)
    if (disposed) return
    if (isJobActive(task) && pending.value?.sending) delete ui.pending[conversation]
    if (task.result) accept({...task.result, question:task.question || ""})
    void observe(task)
  } catch (e) {
    if (!(e instanceof ApiError && e.status === 404)) await handle(e)
  } finally { loading.value = false }
}
onMounted(recover)

// 首次提交尚在路上时切回，等待原请求受理后再查，避免再次提交。
watch(() => pending.value?.sending, (now,before) => {
  if (before && now === undefined && !submittedHere.value && !disposed) void recover()
})

async function create() {
  creating.value = true
  try {
    const row = await createConversation()
    await queries.invalidateQueries({queryKey:['conversations',user]})
    if (!disposed) await router.push('/chat/' + row.id)
  } catch (e) { await handle(e) }
  finally { creating.value = false }
}

async function ask() {
  if (running.value || loading.value || pending.value?.sending) return
  const draft = pending.value || { key:crypto.randomUUID(),question:question.value.trim(),sending:false }
  if (!draft.question) return
  error.value = ''
  submittedHere.value = true
  manager.detach()
  ui.pending[conversation] = {...draft,sending:true}
  question.value = ''
  try {
    const task = await submitJob({conversation_id:conversation,question:draft.question},draft.key)
    if (pending.value?.key !== draft.key) return
    delete ui.pending[conversation]
    void observe(task)
    void queries.invalidateQueries({queryKey:['job-summary',user]})
  } catch (e) {
    if (pending.value?.key !== draft.key) return
    if (e instanceof ApiError && e.status < 500) {
      delete ui.pending[conversation]
      question.value = draft.question
    } else pending.value.sending = false
    await handle(e)
  }
}

async function cancel() {
  const current = manager.task
  if (!current || cancelling.value) return
  cancelling.value = true
  try { void observe(await requestCancellation(current.task_id)) }
  catch (e) { await handle(e) }
  finally { cancelling.value = false }
}
</script>

<template>
  <WorkbenchLayout>
    <template #sessions>
      <ConversationList :current="conversation" :user="user" :status="manager.task?.status" :busy="creating" @create="create"/>
    </template>
    <section v-if="!conversation" class="welcome">
      <small>企业知识库 · 财务研究</small>
      <h1>想了解哪家公司的年报？</h1>
      <p>新建会话，或从左侧继续上次的分析。点击回答中的引用，就能核对年报原页。</p>
    </section>
    <template v-else>
      <MessageList :turns="turns" :pending="pending?.question || (running ? manager.task?.question || '' : '')">
        <template #older>
          <button v-if="hasNextPage" class="plain" :disabled="isFetchingNextPage" @click="fetchNextPage()">加载更早消息</button>
          <p v-if="isPending">正在载入会话…</p>
        </template>
        <p v-if="!turns.length && !manager.task && !pending && !isPending && !error">输入问题，开始核对年报。</p>
        <p v-if="pending">{{ pending.sending ? '正在提交…' : '尚未确认受理，请用原问题重试' }}</p>
        <ExecutionTimeline v-if="manager.task" :status="state" :events="manager.events" :incomplete="manager.incomplete"/>
        <p v-if="manager.task?.status==='failed'" role="alert">{{ manager.task.failure_hint || '本次问答未完成，请稍后重试。' }} 排查编号 {{ manager.task.task_id }}</p>
        <p v-if="manager.warning">{{ manager.warning }} <button class="plain" @click="recover">重新连接</button></p>
      </MessageList>
      <QuestionInput v-model="question" :running="running" :retry="!!pending && !pending.sending"
        :busy="loading || creating || cancelling || !!pending?.sending" :stopping="manager.task?.status==='cancelling'"
        @ask="ask" @cancel="cancel"/>
    </template>
    <p v-if="error" role="alert">{{ error }}</p>
    <template #evidence><EvidencePanel @denied="e => e.status===404 ? discardView() : handle(e)"/></template>
  </WorkbenchLayout>
</template>
