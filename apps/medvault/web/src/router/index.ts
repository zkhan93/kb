import { createRouter, createWebHistory } from 'vue-router'
import { api, setUnauthorizedHandler } from '@/api'

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes: [
    { path: '/login', name: 'login', component: () => import('../views/LoginView.vue'), meta: { public: true } },
    { path: '/', name: 'people', component: () => import('../views/PeopleView.vue') },
    { path: '/people/:id/:tab?', name: 'person', component: () => import('../views/PersonView.vue'), props: true },
    { path: '/documents/:id', name: 'document', component: () => import('../views/DocumentView.vue'), props: true },
  ],
})

router.beforeEach((to) => {
  if (!to.meta.public && !api.loggedIn) return { name: 'login' }
})

setUnauthorizedHandler(() => void router.push({ name: 'login' }))

export default router
