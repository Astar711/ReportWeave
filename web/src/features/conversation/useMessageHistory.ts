import { computed, ref } from 'vue'
import { useInfiniteQuery } from '@tanstack/vue-query'
import { listTurns, pageSize } from './conversationApi'
import type { Models } from '../../shared/api/http'

export type Turn = Models['AnswerView'] & { question:string }

// 后端每页按时间正序，但返回页序从新到旧。实时结果与历史按 run_id 合并。
export function mergeTurns(pages: Turn[][], recent: Turn[]) {
  const turns = new Map<string, Turn>()
  for (const page of [...pages].reverse()) for (const row of page) turns.set(row.run_id, row)
  for (const row of recent) if (!turns.has(row.run_id)) turns.set(row.run_id, row)
  return [...turns.values()]
}

export function useMessageHistory(user:string, conversation:string) {
  const recent = ref<Turn[]>([])
  // 每次打开生成独立查询，上一页的旧授权缓存永远不会先行展示。
  const history = useInfiniteQuery({
    queryKey:['turns',user,conversation,crypto.randomUUID()],
    enabled: !!conversation, gcTime:0, refetchOnWindowFocus:false, refetchOnReconnect:false,
    initialPageParam:0,
    queryFn: ({pageParam,signal}) => listTurns(conversation,pageParam,signal),
    getNextPageParam: (last,pages) => last.length === pageSize ? mergeTurns(pages,recent.value).length : undefined,
  })
  const turns = computed(() => mergeTurns(history.data.value?.pages || [],recent.value))
  function accept(row: Turn) {
    if (row.conversation_id === conversation && !turns.value.some(t => t.run_id === row.run_id)) recent.value.push(row)
  }
  return { history, turns, accept }
}
