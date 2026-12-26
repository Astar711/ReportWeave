import type { components } from './schema'
export type Models = components['schemas']

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message) }
}

// 身份代次隔离旧请求，防止退出后收到上一账号的结果。
let epoch = 0
export function invalidateRequests() { epoch++ }

export async function request(path: string, init: RequestInit = {}) {
  const generation = epoch
  const headers = new Headers(init.headers)
  if (init.method && !['GET','HEAD','OPTIONS'].includes(init.method.toUpperCase())) {
    headers.set('X-Requested-With', 'ReportWeave')
    if (init.body && !(init.body instanceof FormData)) headers.set('Content-Type', 'application/json')
  }
  const res = await fetch('/api/v1' + path, { ...init, credentials: 'same-origin', headers })
  if (generation !== epoch) throw new DOMException('身份已切换', 'AbortError')
  if (!res.ok) {
    const body = await res.json().catch(() => ({}))
    if (generation !== epoch) throw new DOMException('身份已切换', 'AbortError')
    // 管理写入被拒时同步检查当前角色，不能根据单个 403 推断整组权限失效。
    if ([401,403].includes(res.status) && (path.startsWith('/admin/') || path.startsWith('/rag/') || path.startsWith('/knowledge-bases'))) {
      window.dispatchEvent(new Event('management-denied'))
    }
    throw new ApiError(res.status, body.detail || '请求失败')
  }
  return res
}

export async function json<T>(path: string, init?: RequestInit): Promise<T> {
  const generation = epoch
  const res = await request(path, init)
  const body = res.status === 204 ? undefined : await res.json()
  if (generation !== epoch) throw new DOMException('身份已切换', 'AbortError')
  return body as T
}

export function post<T>(path: string, data?: unknown, key?: string, signal?: AbortSignal) {
  return json<T>(path, { method: 'POST', body: JSON.stringify(data), signal,
    headers: key ? { 'Idempotency-Key': key } : {} })
}

export function message(error: unknown) {
  return error instanceof ApiError ? error.message : '连接异常，请检查网络后重试'
}
