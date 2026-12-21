import { defineStore } from 'pinia'
import { ref } from 'vue'
import { ApiError, message } from '../../shared/api/http'
import { frames, type Frame, type Progress } from '../../shared/api/sse'
import { getJob, subscribeProgress, type JobSnapshot } from './jobApi'

export const isJobActive = (task?: Pick<JobSnapshot, "status">) => !!task && ['queued','running','cancelling'].includes(task.status)

export function applyFrame(state: { seq: number; stage: string }, frame: Frame) {
  if (frame.type === 'reset') {
    state.seq = frame.seq
    state.stage = '记录已过期，等待新进度'
  } else if (frame.type === 'progress' && frame.data.seq > state.seq) {
    state.seq = frame.data.seq
    state.stage = frame.data.stage
  }
}

export const labels: Record<string,string> = {
  queued:'排队中', running:'执行中', model:'正在分析', tool:'查阅年报', verification:'核验中',
  repair:'正在修正', completed:'已完成', failed:'执行失败', timed_out:'已超时',
  cancelling:'正在停止', cancelled:'已停止',
}

// 仅当前任务持有连接。切换时按任务保留脱敏进度，不保留答案或提问。

export const useJobProgress = defineStore('tasks', () => {
  const task = ref<JobSnapshot>()
  const progress = ref({ seq: 0, stage: '' })
  const warning = ref('')
  const events = ref<Progress[]>([])
  const incomplete = ref(false)
  const saved = new Map<string,{events:Progress[]; seq:number; stage:string; incomplete:boolean}>()
  let controller: AbortController | undefined

  // AbortController 仅终止订阅，旧流不能向新会话写入。
  function detach() {
    if (task.value) {
      saved.set(task.value.task_id, {events:events.value, ...progress.value, incomplete:incomplete.value})
      if (saved.size > 50) saved.delete(saved.keys().next().value!)
    }
    events.value = []
    incomplete.value = false
    controller?.abort()
    task.value = undefined
    warning.value = ''
    progress.value = { seq: 0, stage: '' }
  }

  function clear() {
    detach()
    saved.clear()
  }

  // SSE 仅用于进度，最终结果统一从鉴权详情接口读取。
  async function observeJob(initial: JobSnapshot) {
    detach()
    const snapshot = saved.get(initial.task_id)
    if (snapshot) {
      events.value = snapshot.events
      incomplete.value = snapshot.incomplete
      progress.value = {seq:snapshot.seq,stage:snapshot.stage}
    }
    task.value = initial
    controller = new AbortController()
    const { signal } = controller
    const id = initial.task_id
    let failures = 0
    // 已完成任务只补读缺少的脱敏阶段，禁止再次发起推理。
    while (!signal.aborted && (isJobActive(task.value) || progress.value.seq < initial.last_seq)) {
      try {
        const res = await subscribeProgress(id, progress.value.seq, signal)
        if (!res.body) throw Error()
        for await (const frame of frames(res.body)) {
          if (signal.aborted) return
          warning.value = ''
          if (frame.type === 'reset') {
            incomplete.value = true
            events.value = []
          } else if (frame.type === 'progress' && frame.data.seq > progress.value.seq) {
            events.value.push(frame.data)
          }
          applyFrame(progress.value, frame)
          if (frame.type === 'end') break
        }
        if (signal.aborted) return
        if (!isJobActive(initial)) return
        const updated = await getJob(id)
        if (signal.aborted) return
        task.value = updated
        if (!isJobActive(updated)) { warning.value = ''; return }
        // 流结束但任务仍在运行，按上次成功处理的序号续订。
        throw Error()
      } catch (e) {
        if (signal.aborted) return
        if (e instanceof ApiError && [401,403,404].includes(e.status)) {
          clear()
          throw e
        }
        if (++failures > 5) { warning.value = message(e); return }
        warning.value = '连接中断，正在重新订阅…'
        await new Promise(resolve => setTimeout(resolve, Math.min(500 * 2 ** failures, 8000)))
      }
    }
  }
  return { task, progress, events, incomplete, warning, clear, detach, observeJob }
})
