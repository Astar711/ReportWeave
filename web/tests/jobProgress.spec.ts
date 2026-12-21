import { createPinia, setActivePinia } from 'pinia'
import { expect, test, vi, afterEach } from 'vitest'
import { applyFrame, useJobProgress } from '../src/features/chat/jobProgress'
import type { JobSnapshot } from '../src/features/chat/jobApi'

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers() })
const task: JobSnapshot = { task_id:'abc',conversation_id:'one',status:'running',last_seq:0 }
test('相同序号不重复应用', () => {
  const state = {seq:2,stage:'model'}
  applyFrame(state, {type:'progress',data:{seq:2,stage:'running',elapsed_ms:0}})
  expect(state.stage).toBe('model')
})
test('流意外结束，先查询再按游标恢复订阅', async () => {
  vi.useFakeTimers()
  setActivePinia(createPinia())
  const fetch = vi.fn()
    .mockResolvedValueOnce(new Response('event: progress\ndata: {"seq":1,"stage":"model","elapsed_ms":5}\n\n'))
    .mockResolvedValueOnce(Response.json(task))
    .mockResolvedValueOnce(new Response('event: end\ndata: {"status":"completed"}\n\n'))
    .mockResolvedValueOnce(Response.json({...task,status:'completed'}))
  vi.stubGlobal('fetch',fetch)
  const manager = useJobProgress()
  const done = manager.observeJob(task)
  await vi.advanceTimersByTimeAsync(1500)
  await done
  expect(fetch.mock.calls[2][0]).toContain('after=1')
  expect(manager.task?.status).toBe('completed')
})
test('退出只中断订阅，迟到帧不能写回', async () => {
  setActivePinia(createPinia())
  const fetch = vi.fn().mockResolvedValue(new Response('event: reset\ndata: {"seq":9}\n\n'))
  vi.stubGlobal('fetch',fetch)
  const manager = useJobProgress()
  const done = manager.observeJob(task)
  manager.clear()
  await done
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(manager.task).toBeUndefined()
  expect(manager.progress.seq).toBe(0)
})

test('切回原任务后沿用独立游标，过期事件提示记录不完整', async () => {
  setActivePinia(createPinia())
  const fetch = vi.fn()
    .mockResolvedValueOnce(new Response('event: reset\ndata: {"seq":4}\n\nevent: end\ndata: {"status":"completed"}\n\n'))
    .mockResolvedValueOnce(new Response('event: progress\ndata: {"seq":5,"stage":"tool","elapsed_ms":9}\n\nevent: end\ndata: {"status":"completed"}\n\n'))
  vi.stubGlobal('fetch',fetch)
  const store = useJobProgress()
  await store.observeJob({...task,status:'completed',last_seq:4})
  expect(store.incomplete).toBe(true)
  await store.observeJob({...task,task_id:'other',status:'completed'})
  expect(store.progress.seq).toBe(0)
  await store.observeJob({...task,status:'completed',last_seq:5})
  expect(fetch.mock.calls[1][0]).toContain('after=4')
  expect(store.events.map(e => e.seq)).toEqual([5])
  expect(store.incomplete).toBe(true)
})
