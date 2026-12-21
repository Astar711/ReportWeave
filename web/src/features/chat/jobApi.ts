import { json, post, request, type Models } from '../../shared/api/http'
export type JobSnapshot = Models['TaskView']
const base = '/chat-tasks'
export const submitJob = (body: Models['NewTask'], key: string) =>
  post<JobSnapshot>(base, body, key, AbortSignal.timeout(15000))
export const findLatestJob = (id: string) => json<JobSnapshot>(base + '?conversation_id=' + encodeURIComponent(id))
export const getJob = (id: string) => json<JobSnapshot>(base + '/' + id)
export const requestCancellation = (id: string) => post<JobSnapshot>(base + '/' + id + '/cancel')
export const subscribeProgress = (id: string, seq: number, signal: AbortSignal) =>
  request(base + '/' + id + '/events?after=' + seq, {signal, headers: {Accept: 'text/event-stream'}})

// 每批最多 100 个会话，避免超长 URL。
export async function jobSummaries(ids:string[], signal:AbortSignal) {
  const rows: Models['JobSummary'][] = []
  for (let i=0; i<ids.length; i+=100) {
    const params = new URLSearchParams()
    ids.slice(i,i+100).forEach(id => params.append('conversation_id',id))
    rows.push(...await json<Models['JobSummary'][]>(base+'/summary?'+params,{signal}))
  }
  return rows
}
