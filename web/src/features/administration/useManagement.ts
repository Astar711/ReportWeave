import { ref } from 'vue'
import { useQueryClient } from '@tanstack/vue-query'
import { message } from '../../shared/api/http'
import { identity } from '../auth/useSession'

// 管理查询按操作者隔离。口令仅传入本次请求，不进入查询或变更缓存。
export function useManagement() {
  const queries = useQueryClient()
  const key = ['management',identity.value!.id]
  const busy = ref(false), error = ref(''), offset = ref(0)
  async function run(action:()=>Promise<unknown>) {
    if (busy.value) return false
    busy.value = true
    error.value = ''
    try {
      await action()
      await queries.invalidateQueries({queryKey:key})
      return true
    } catch (e) { error.value = message(e); return false }
    finally { busy.value = false }
  }
  return {key,busy,error,offset,run}
}
