import { defineStore } from 'pinia'
import type { Models } from '../shared/api/http'

// 引用只在选中的轮次内有效，事实 ID 不跨回答复用。
export type Selection = {
  runId: string
  factId?: string
  citation: Models['Citation']
}
export const useWorkbench = defineStore('workbench', {
  state: () => ({
    selection: undefined as Selection | undefined,
    collapsed: false,
    drafts: {} as Record<string,string>,
    pending: {} as Record<string,{ key:string; question:string; sending:boolean }>,
  }),
})
