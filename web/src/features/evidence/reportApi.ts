import { json, request, type Models } from '../../shared/api/http'

export const reportDetail = (version:string, signal:AbortSignal) =>
  json<Models['ScopedReport']>('/reports/'+encodeURIComponent(version), {signal})

// 不直接信任返回的任意 URL，浏览器只展示受权接口返回的 PNG。
export async function reportImage(version:string, page:number, signal:AbortSignal) {
  const response = await request('/reports/'+encodeURIComponent(version)+'/pages/'+page,{signal})
  if (response.headers.get('content-type') !== 'image/png') throw Error('无效原页')
  return response.blob()
}
