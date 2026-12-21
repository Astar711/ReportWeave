import { it,expect,vi,afterEach } from 'vitest'
import { redirectFor } from '../src/features/auth/pageAccess'
import { restore,clearSession,viewGeneration } from '../src/features/auth/useSession'
import { pinia,queries } from '../src/app/plugins'
import { useWorkbench } from '../src/stores/workbench'
import { request } from '../src/shared/api/http'

afterEach(()=>{ clearSession(); vi.unstubAllGlobals() })
it('管理角色可直接进入相应工作台',()=>{
  expect(redirectFor('chat',['user:manage'])).toBe('employees')
  expect(redirectFor('employees',['document:manage'])).toBe('libraries')
  expect(redirectFor('libraries',['chat:ask'])).toBe('chat')
  expect(redirectFor('chat',[])).toBe('denied')
})
it('可读版本未减少时保留页面，撤权清除，换账号清空草稿',async()=>{
  let id='a', reports=[{document_version_id:'v'}]
  vi.stubGlobal('fetch',async (path:string)=>Response.json(path.endsWith('/me')?
    {id,permissions:['chat:ask','report:read']}:reports))
  await restore()
  const ui=useWorkbench(pinia)
  ui.drafts.c='原账号'
  queries.setQueryData(['turns','a'],['sensitive'])
  const before=viewGeneration.value
  await restore()
  expect(viewGeneration.value).toBe(before)
  reports=[]
  await restore()
  expect(queries.getQueryData(['turns','a'])).toBeUndefined()
  expect(viewGeneration.value).toBeGreaterThan(before)
  id='b'
  await restore()
  expect(ui.drafts.c).toBeUndefined()
})
it('管理写请求统一携带防跨站请求头',async()=>{
  const fetch=vi.fn(async (_url:string,_init:RequestInit)=>new Response(null,{status:204}))
  vi.stubGlobal('fetch',fetch)
  for (const method of ['PATCH','PUT','DELETE']) await request('/test',{method})
  for (const [,init] of fetch.mock.calls) expect(new Headers(init.headers).get('X-Requested-With')).toBe('ReportWeave')
})
