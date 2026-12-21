import { json, post, type Models } from '../../shared/api/http'
export const me = () => json<Models['IdentityView']>('/auth/me')
export const login = (body: Models['Login']) => post<Models['LoginView']>('/auth/login', body)
export const logout = () => post<void>('/auth/logout')
export const change = (body: Models['Change']) => post<void>('/auth/change-password', body)
