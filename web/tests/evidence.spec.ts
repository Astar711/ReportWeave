import { afterEach, expect, test, vi } from 'vitest'
import { effectScope, ref, nextTick } from 'vue'
import { useReportPage } from '../src/features/evidence/useReportPage'
import type { Selection } from '../src/stores/workbench'

function select(version:string): Selection {
  return {runId:'run',factId:'revenue',citation:{document_version_id:version,chunk_id:'block',quote:'123.45',pdf_page:2}}
}
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })
test('同值不同年报，迟到图片不覆盖新选择，卸载释放 URL', async () => {
  const selection = ref(select('a'))
  let finish!: (value:Response) => void
  const old = new Promise<Response>(resolve => { finish = resolve })
  const image = () => new Response('image',{headers:{'Content-Type':'image/png'}})
  const fetch = vi.fn().mockResolvedValueOnce(Response.json({document_version_id:'a'}))
    .mockReturnValueOnce(old).mockResolvedValueOnce(Response.json({document_version_id:'b'}))
    .mockResolvedValueOnce(image())
  vi.stubGlobal('fetch',fetch)
  const create = vi.spyOn(URL,'createObjectURL').mockReturnValue('blob:b')
  const revoke = vi.spyOn(URL,'revokeObjectURL').mockImplementation(()=>{})
  const scope = effectScope()
  const page = scope.run(() => useReportPage(()=>selection.value,vi.fn()))!
  await vi.waitFor(()=>expect(fetch).toHaveBeenCalledTimes(2))
  selection.value = select('b')
  await vi.waitFor(()=>expect(page.url.value).toBe('blob:b'))
  finish(image())
  await nextTick()
  expect(create).toHaveBeenCalledTimes(1)
  expect(page.report.value?.document_version_id).toBe('b')
  scope.stop()
  expect(revoke).toHaveBeenCalledWith('blob:b')
})
test('资料不可见时关闭旧预览，不尝试直接访问归档', async () => {
  const denied = vi.fn()
  const fetch = vi.fn().mockResolvedValue(Response.json({detail:'资料不可用'},{status:404}))
  vi.stubGlobal('fetch',fetch)
  const scope = effectScope()
  scope.run(()=>useReportPage(()=>select('a'),denied))
  await vi.waitFor(()=>expect(denied).toHaveBeenCalledTimes(1))
  expect(fetch).toHaveBeenCalledTimes(1)
  scope.stop()
})
