import { shallowRef } from 'vue'
import { queries, pinia } from '../../app/plugins'
import { json, invalidateRequests, type Models } from '../../shared/api/http'
import { useJobProgress } from '../chat/jobProgress'
import { useWorkbench } from '../../stores/workbench'
import { me } from './authenticationApi'

// 只比较可阅读版本的集合。多库共享时撤销一条路径不会误清仍有效的资料。
let versions = new Set<string>()
export const viewGeneration = shallowRef(0)
export function discardView() {
  useJobProgress(pinia).clear()
  useWorkbench(pinia).selection = undefined
  queries.removeQueries({queryKey:['job-summary']})
  queries.removeQueries({queryKey:['turns']})
  queries.removeQueries({queryKey:['management']})
  queries.removeQueries({queryKey:['conversations']})
  viewGeneration.value++
}

export const identity = shallowRef<Models['IdentityView']>()

// 退出时同时清理服务端缓存和本地订阅。
export function clearSession() {
  versions.clear()
  viewGeneration.value++
  invalidateRequests()
  identity.value = undefined
  useJobProgress(pinia).clear()
  useWorkbench(pinia).$reset()
  queries.clear()
}

// 服务端身份是路由守卫的依据。
export async function restore() {
  const {current, readable} = await queries.fetchQuery({ queryKey:['me'], staleTime:0, queryFn:async () => {
    const current = await me()
    const rows = current.permissions.includes('report:read') ? await json<Models['ScopedReport'][]>('/reports') : []
    return {current, readable:new Set(rows.map(row=>row.document_version_id))}
  }})
  if (identity.value && identity.value.id !== current.id) clearSession()
  if (identity.value && (identity.value.permissions.some(p=>!current.permissions.includes(p))
    || [...versions].some(v=>!readable.has(v)))) discardView()
  versions = readable
  identity.value = current
  return current
}
