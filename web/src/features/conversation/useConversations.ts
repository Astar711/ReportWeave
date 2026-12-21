import { computed, type Ref } from 'vue'
import { useInfiniteQuery, useQuery } from '@tanstack/vue-query'
import { listConversations, pageSize } from './conversationApi'
import { jobSummaries } from '../chat/jobApi'
import { isJobActive } from '../chat/jobProgress'

// 侧栏只查询元数据。首次读取摘要后，仅后台有活动任务时轮询。
export function useConversations(user: string, current: string, local: Ref<string | undefined>) {
  const list = useInfiniteQuery({
    queryKey: ['conversations', user], initialPageParam: 0,
    queryFn: ({pageParam, signal}) => listConversations(pageParam, signal),
    getNextPageParam: (last, pages) => last.length === pageSize ? pages.length * pageSize : undefined,
    refetchOnWindowFocus: false, staleTime: 30000,
  })
  const rows = computed(() => [...new Map(list.data.value?.pages.flat().map(row => [row.id, row])).values()])
  const ids = computed(() => rows.value.map(row => row.id).filter(id => id !== current))
  const summary = useQuery({
    queryKey: ['job-summary', user, ids],
    enabled: computed(() => ids.value.length > 0),
    queryFn: ({signal}) => jobSummaries(ids.value, signal),
    refetchInterval: query => query.state.data?.some(isJobActive) ? 7000 : false,
    gcTime: 0,
  })
  const statuses = computed(() => ({
    ...Object.fromEntries((summary.data.value || []).map(row => [row.conversation_id, row.status])),
    [current]: local.value,
  }))
  return {list, rows, statuses}
}
