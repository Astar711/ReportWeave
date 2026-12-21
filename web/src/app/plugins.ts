import { createPinia } from 'pinia'
import { QueryClient } from '@tanstack/vue-query'

export const pinia = createPinia()
export const queries = new QueryClient({ defaultOptions: { queries: { retry: false } } })
