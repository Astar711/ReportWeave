// 页面入口与路由守卫共用规则，后端仍对每次操作独立鉴权。
export const requirements:Record<string,string> = {
  chat:'chat:ask',employees:'user:manage',libraries:'document:manage',rag:'document:manage',
}
export function redirectFor(page:string,permissions:string[]) {
  const needed = requirements[page]
  if (needed && !permissions.includes(needed)) {
    return Object.keys(requirements).find(name=>permissions.includes(requirements[name]!)) || 'denied'
  }
}
