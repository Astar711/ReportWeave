import { redirectFor } from '../features/auth/pageAccess'
import type { Router } from 'vue-router'
import { clearSession, restore } from '../features/auth/useSession'
import { ApiError } from '../shared/api/http'

export function registerGuards(router: Router) {
  router.beforeEach(async to => {
    if (to.name === 'login') return
    try {
      const user = await restore()
      const name = redirectFor(String(to.name),user.permissions)
      if (name) return { name }
    } catch (e) {
      clearSession()
      if (e instanceof ApiError && e.status === 403) {
        if (to.name === 'change') return
        return { name: 'change' }
      }
      return { name: 'login', query: { reason: e instanceof ApiError && e.status === 401 ? 'auth' : 'network' } }
    }
  })
}
