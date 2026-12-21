import { json, post, type Models } from '../../shared/api/http'
const base = '/knowledge-bases'
export const options = (offset:number) => json<Models['LibraryOption'][]>(base+'/management?offset='+offset)
export const catalog = (offset:number) => json<Models['LibraryDetail'][]>(base+'/catalog?offset='+offset)
export const bindings = (id:string,offset:number) => json<string[]>(base+'/'+id+'/documents?offset='+offset)
export const saveLibrary = (id:string,name:string,description:string) => id
  ? json(base+'/'+id,{method:'PATCH',body:JSON.stringify({name,description})})
  : post(base,{name,description})
export const archive = (id:string) => post(base+'/'+id+'/archive')
export const bind = (id:string,version:string,enabled:boolean) =>
  json(base+'/'+id+'/documents/'+encodeURIComponent(version),{method:enabled?'PUT':'DELETE'})
