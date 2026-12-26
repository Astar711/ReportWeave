import { afterEach, expect, it, vi } from 'vitest'
import { experiment, sample, enqueue, builds, cancelBuild, evaluate } from '../src/features/rag/api'

afterEach(()=>vi.unstubAllGlobals())

it('上传时由浏览器生成 multipart 边界，常规预览仍使用 JSON', async()=>{
  const send=vi.fn(async (_url:string, _init:RequestInit)=>new Response('{}'))
  vi.stubGlobal('fetch',send)
  const file=new File(['%PDF-'],'report.pdf',{type:'application/pdf'})
  const plan={queries:['营收'],modes:['dense']}
  await experiment('kb',file,plan)
  const [path,init]=send.mock.calls[0]
  expect(path).toBe('/api/v1/rag/kb/experiments')
  expect(new Headers(init.headers).get('Content-Type')).toBeNull()
  expect(new Headers(init.headers).get('X-Requested-With')).toBe('ReportWeave')
  expect((init.body as FormData).get('plan')).toBe(JSON.stringify(plan))
  expect(((init.body as FormData).get('pdf') as File).name).toBe('report.pdf')
  await sample('kb','doc',1,{clean:false})
  expect(new Headers(send.mock.calls[1][1].headers).get('Content-Type')).toBe('application/json')
})

it('构建请求只传快照标识，取消绑定到当前知识库与版本',async()=>{
  const send=vi.fn(async (_url:string,_init:RequestInit)=>new Response('{}'))
  vi.stubGlobal('fetch',send)
  await enqueue('kb','saved')
  await builds('kb')
  await cancelBuild('kb','version')
  expect(send.mock.calls.map(([url])=>url)).toEqual([
    '/api/v1/rag/kb/builds','/api/v1/rag/kb/builds','/api/v1/rag/kb/builds/version/cancel'
  ])
  expect(send.mock.calls[0][1].body).toBe('{"profile":"saved"}')
  expect(send.mock.calls[2][1].method).toBe('POST')
})

it('对照请求固定索引、标注集和同批题号，不发送参考答案',async()=>{
  const send=vi.fn(async (_url:string,_init:RequestInit)=>new Response('{}'))
  vi.stubGlobal('fetch',send)
  const strategies={A:{mode:'bm25'},B:{mode:'hybrid'}}
  await evaluate('kb','idx','hash',['single-01'],strategies,5)
  expect(send.mock.calls[0][0]).toBe('/api/v1/rag/kb/benchmark')
  expect(JSON.parse(String(send.mock.calls[0][1].body))).toEqual({
    index_version:'idx',dataset:'hash',cases:['single-01'],strategies,k:5
  })
})
