import { json, post, type Models } from '../../shared/api/http'
const users = '/admin/users'
export const employees = (offset:number) => json<Models['User'][]>(users+'?offset='+offset)
export const createEmployee = (username:string,display_name:string,password:string) =>
  post(users,{username,display_name,password})
export const resetPassword = (id:string,password:string) => post(users+'/'+id+'/reset-password',{password})
export const changeStatus = (row:Models['User']) => json(users+'/'+row.id+'/status',{
  method:'PATCH',body:JSON.stringify({status:row.status==='active'?'disabled':'active'}),
})
export const inspect = (id:string) => json<Models['AccessScope']>(users+'/'+id+'/access')
export const setAccess = (id:string,kind:'roles'|'grants',key:string,enabled:boolean) =>
  json(users+'/'+id+'/'+kind+'/'+encodeURIComponent(key),{method:enabled?'PUT':'DELETE'})
