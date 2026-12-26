import { createRouter, createWebHistory } from 'vue-router'
import { registerGuards } from './guards'

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/chat' },
    { path: '/login', name: 'login', component: () => import('../features/auth/LoginPage.vue') },
    { path: '/change-password', name: 'change', component: () => import('../features/auth/ChangePasswordPage.vue') },
    { path: '/chat/:id?', name: 'chat', component: () => import('../features/chat/ChatPage.vue') },
    { path:'/employees', name:'employees', component:()=>import('../features/administration/UsersPage.vue') },
    { path:'/rag', name:'rag', component:()=>import('../features/rag/WorkbenchPage.vue') },
    { path:'/libraries', name:'libraries', component:()=>import('../features/knowledge/KnowledgeBasesPage.vue') },
    { path: '/denied', name: 'denied', component: { render: () => '当前账号没有工作台访问权限，请联系管理员。' } },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})
registerGuards(router)
