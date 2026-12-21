import { post, json, type Models } from '../../shared/api/http'
export const createConversation = () => post<Models['ConversationView']>('/conversations')
export const pageSize = 20
export const listConversations = (offset: number, signal: AbortSignal) =>
  json<Models['ConversationView'][]>('/conversations?offset='+offset+'&limit='+pageSize, { signal })
export const listTurns = (id: string, offset: number, signal: AbortSignal) =>
  json<Models['HistoryView'][]>('/conversations/'+encodeURIComponent(id)+'/messages?offset='+offset+'&limit='+pageSize, {signal})
